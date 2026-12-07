from __future__ import annotations

import asyncio
import io
import os
import socket
import tempfile
import time
import warnings
from collections.abc import Awaitable, Callable, Iterable
from pathlib import Path

import httpcore
import pytest
from PIL import Image as PILImage

from swiftpy import (
    Application,
    Http,
    HttpRequest,
    Image,
    ImageDecodeError,
    ImageOperationError,
    ImageSecurityError,
    ImageSourceError,
    PillowImageDriver,
    Storage,
    TestClient,
    UploadedFile,
)
from swiftpy.core.container import set_container
from swiftpy.filesystem.exceptions import PathTraversalError
from swiftpy.images.drivers.base import EncodedImageResult
from swiftpy.images.formats import ImageFormatSpec
from swiftpy.images.image import (
    _assert_safe_url,
    _get_ssl_context,
    _SsrfPinnedNetworkBackend,
)
from swiftpy.images.pipeline import ImageOperation
from tests.images.conftest import (
    create_storage_app,
    make_exif_jpeg_with_gps,
    make_png_bomb_header,
    make_quadrant_png,
    make_solid_png,
)


async def test_decompression_bomb_and_dimension_and_byte_caps_enforced(
    tmp_path: Path,
) -> None:
    create_storage_app(
        tmp_path,
        images_cfg={
            "max_pixels": 10_000,
            "max_dimension": 200,
            "max_input_bytes": 4_096,
        },
    )

    # 1. PNG header claiming 200x200 (40k > max_pixels=10k) and 30kx30k rejected BEFORE pixel decode
    small_bomb = make_png_bomb_header(200, 200)
    with pytest.raises(ImageSecurityError, match="pixel count"):
        await Image.from_bytes(small_bomb).to_bytes()

    huge_bomb = make_png_bomb_header(30_000, 30_000)
    with pytest.raises(ImageSecurityError, match="decompression pixel bounds|pixel count"):
        await Image.from_bytes(huge_bomb).to_bytes()

    # Extreme aspect-ratio image (500x1 = 500px <= max_pixels, > max_dimension=200) blocked on decode
    wide_bomb = make_png_bomb_header(500, 1)
    with pytest.raises(ImageSecurityError, match="maximum allowed dimension"):
        await Image.from_bytes(wide_bomb).to_bytes()

    # 100M px header (above Pillow's 89.47M warning threshold) emits NO DecompressionBombWarning
    warn_bomb = make_png_bomb_header(10_000, 10_000)
    with warnings.catch_warnings(record=True) as caught_warnings:
        warnings.simplefilter("always")
        with pytest.raises(
            ImageSecurityError, match="maximum allowed dimension|pixel count"
        ):
            await Image.from_bytes(warn_bomb).to_bytes()
    assert not any(
        w.category.__name__ == "DecompressionBombWarning" for w in caught_warnings
    )

    # Local FIFO named pipe rejected cleanly without blocking worker thread
    fifo_path = tmp_path / "blocking.fifo"
    os.mkfifo(fifo_path)
    with pytest.raises(ImageSourceError, match="regular file"):
        await asyncio.wait_for(Image.from_path(fifo_path).to_bytes(), timeout=1.0)

    # 2. Oversized target dimension rejected
    small = Image.from_bytes(make_solid_png(20, 20))
    with pytest.raises(ImageSecurityError, match="maximum allowed dimension"):
        await small.resize(500, 10).to_bytes()

    with pytest.raises(ImageSecurityError, match="maximum allowed dimension"):
        await small.cover(250, 250).to_bytes()

    # 3. max_input_bytes enforced on bytes, local file, and pipeline length
    with pytest.raises(ImageSourceError, match="exceeds limit"):
        await Image.from_bytes(b"A" * 5_000).to_bytes()

    oversized_path = tmp_path / "big.bin"
    oversized_path.write_bytes(b"B" * 5_000)
    with pytest.raises(ImageSourceError, match="exceeds limit"):
        await Image.from_path(oversized_path).to_bytes()

    # 4. Pipeline operation count cap
    chained = small
    for _ in range(64):
        chained = chained.flip_horizontally()
    with pytest.raises(ImageOperationError, match="64"):
        chained.flip_horizontally()


async def test_ssrf_blocks_private_loopback_metadata_dns_and_redirects(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    create_storage_app(tmp_path)
    png = make_solid_png(16, 16)

    for blocked_url in (
        "http://127.0.0.1/avatar.png",
        "http://localhost/avatar.png",
        "http://sub.localhost/avatar.png",
        "http://service.internal/avatar.png",
        "http://printer.local/avatar.png",
        "http://169.254.169.254/latest/meta-data/",
        "http://[::1]/avatar.png",
        "http://[fd00::1]/avatar.png",
        "http://[fe80::1]/avatar.png",
        "http://[::ffff:127.0.0.1]/avatar.png",
        "http://10.0.0.8/internal.png",
        "http://2130706433/decimal-loopback.png",
        "http://0177.0.0.1/octal-loopback.png",
        "http://0x7f000001/hex-loopback.png",
        "http://127.1/short-loopback.png",
        "http://127\u30020\u30020\u30021/idna-dot-loopback.png",
        "http://localhost\u3002/idna-dot-localhost.png",
        "http://\u24db\u24de\u24d2\u24d0\u24db\u24d7\u24de\u24e2\u24e3/unicode-localhost.png",
        "https://user:pass@cdn.example.com/creds.png",
        "http://cdn.example.com@127.0.0.1/cred-confusion.png",
    ):
        with (
            Http.fake({"*": Http.response(png, status=200)}),
            pytest.raises(ImageSecurityError),
        ):
            await Image.from_url(blocked_url).to_bytes()

    for bad_port_url in (
        "http://example.com:99999/a.png",
        "http://example.com:abc/a.png",
        "http://example.com:0/a.png",
    ):
        with pytest.raises(ValueError):
            Image.from_url(bad_port_url)

    for bad_headers in (
        {"Host": "internal.admin"},
        {"host": "internal.admin"},
        {"Transfer-Encoding": "chunked"},
        {"Bad Header": "value"},
        {"": "empty"},
    ):
        with pytest.raises(ValueError):
            Image.from_url("https://cdn.example.com/a.png", headers=bad_headers)

    # Cross-origin and HTTPS->HTTP downgrade redirects strip Authorization/Cookie/X-API-Key
    redirect_log: list[tuple[str, str, str, str, str]] = []

    def _cred_redirect_handler(req: HttpRequest) -> object:
        redirect_log.append(
            (
                req.url(),
                req.header("Authorization"),
                req.header("Cookie"),
                req.header("X-API-Key"),
                req.header("X-Trace-Id"),
            )
        )
        if req.url() == "https://api.example.com/hop1":
            return Http.response(
                b"", status=302, headers={"Location": "https://api.example.com/hop2"}
            )
        if req.url() == "https://api.example.com/hop2":
            return Http.response(
                b"", status=302, headers={"Location": "https://cdn.other.com/hop3"}
            )
        return Http.response(png, status=200)

    with Http.fake(_cred_redirect_handler):
        out = await Image.from_url(
            "https://api.example.com/hop1",
            headers={
                "Authorization": "Bearer secret",
                "Cookie": "sid=123",
                "X-API-Key": "k-secret",
                "X-Trace-Id": "trace-42",
            },
        ).to_bytes()
        assert len(out) > 0

    assert redirect_log == [
        ("https://api.example.com/hop1", "Bearer secret", "sid=123", "k-secret", "trace-42"),
        ("https://api.example.com/hop2", "Bearer secret", "sid=123", "k-secret", "trace-42"),
        ("https://cdn.other.com/hop3", "", "", "", "trace-42"),
    ]

    # HTTPS -> HTTP downgrade on same host also strips sensitive auth headers
    downgrade_log: list[tuple[str, str]] = []

    def _downgrade_handler(req: HttpRequest) -> object:
        downgrade_log.append((req.url(), req.header("Authorization")))
        if req.url().startswith("https://"):
            return Http.response(
                b"", status=302, headers={"Location": "http://api.example.com/plain.png"}
            )
        return Http.response(png, status=200)

    with Http.fake(_downgrade_handler):
        await Image.from_url(
            "https://api.example.com/secure.png",
            headers={"Authorization": "Bearer secret"},
        ).to_bytes()
    assert downgrade_log == [
        ("https://api.example.com/secure.png", "Bearer secret"),
        ("http://api.example.com/plain.png", ""),
    ]

    # Non-redirect 304 status reports HTTP 304 error rather than missing Location
    with (
        Http.fake({"*": Http.response(b"", status=304)}),
        pytest.raises(ImageSourceError, match="HTTP status 304"),
    ):
        await Image.from_url("https://cdn.example.com/not-modified.png").to_bytes()

    # Explicit opt-in permits private/loopback URL
    with Http.fake({"*": Http.response(png, status=200)}):
        ok = await Image.from_url(
            "http://127.0.0.1/avatar.png", allow_private_urls=True
        ).to_bytes()
        assert len(ok) > 0

    # Public URL redirecting to private loopback target is blocked!
    with (
        Http.fake(
            {
                "https://public.example.com/pic.png": Http.response(
                    b"",
                    status=302,
                    headers={"Location": "http://127.0.0.1/admin.png"},
                ),
                "http://127.0.0.1/*": Http.response(png, status=200),
            }
        ),
        pytest.raises(ImageSecurityError),
    ):
        await Image.from_url("https://public.example.com/pic.png").to_bytes()

    # Public URL redirecting to file:// is blocked!
    with (
        Http.fake(
            {
                "https://public.example.com/evil.png": Http.response(
                    b"",
                    status=302,
                    headers={"Location": "file:///etc/passwd"},
                ),
            }
        ),
        pytest.raises(ImageSecurityError),
    ):
        await Image.from_url("https://public.example.com/evil.png").to_bytes()

    # Excessive redirect hops blocked
    with (
        Http.fake(
            {
                "https://public.example.com/*": Http.response(
                    b"",
                    status=302,
                    headers={"Location": "https://public.example.com/next"},
                ),
            }
        ),
        pytest.raises(ImageSecurityError, match="redirects"),
    ):
        await Image.from_url("https://public.example.com/start").to_bytes()

    # DNS resolution returning private IP OR mixed public+private IP blocked (without Http.fake)
    loop = asyncio.get_running_loop()

    async def _fake_getaddrinfo(*args: object, **kwargs: object) -> list[object]:
        return [
            (socket.AF_INET, socket.SOCK_STREAM, 6, "", ("93.184.216.34", 443)),
            (socket.AF_INET, socket.SOCK_STREAM, 6, "", ("192.168.1.50", 443)),
        ]

    monkeypatch.setattr(loop, "getaddrinfo", _fake_getaddrinfo)
    with pytest.raises(ImageSecurityError, match="non-public address"):
        await _assert_safe_url("https://rebind.example.com/a.png", allow_private_urls=False)


async def test_real_http_server_streaming_limits_redirects_timeout_and_dns_pinning(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    create_storage_app(tmp_path, images_cfg={"max_input_bytes": 1_024})
    png = make_solid_png(16, 16, (40, 120, 240, 255))

    async def _serve(
        handler: Callable[[bytes, asyncio.StreamWriter], Awaitable[None]],
    ) -> tuple[asyncio.Server, int]:
        async def _on_conn(
            reader: asyncio.StreamReader, writer: asyncio.StreamWriter
        ) -> None:
            try:
                head = await reader.readuntil(b"\r\n\r\n")
                await handler(head, writer)
            except asyncio.IncompleteReadError:
                pass
            finally:
                writer.close()
                await writer.wait_closed()

        server = await asyncio.start_server(_on_conn, "127.0.0.1", 0)
        sock = server.sockets[0]
        return server, int(sock.getsockname()[1])

    # 1. Real HTTP server + real 302 redirect + Accept-Encoding: identity + cached SSLContext
    seen_heads: list[bytes] = []

    async def _ok_redirect_handler(head: bytes, writer: asyncio.StreamWriter) -> None:
        seen_heads.append(head)
        req_line = head.split(b"\r\n", 1)[0]
        if b"GET /start " in req_line:
            writer.write(
                b"HTTP/1.1 302 Found\r\nLocation: /final.png\r\nContent-Length: 0\r\nConnection: close\r\n\r\n"
            )
        else:
            writer.write(
                f"HTTP/1.1 200 OK\r\nContent-Type: image/png\r\nContent-Length: {len(png)}\r\nConnection: close\r\n\r\n".encode(
                    "ascii"
                )
                + png
            )
        await writer.drain()

    server1, port1 = await _serve(_ok_redirect_handler)
    try:
        with pytest.raises(ImageSecurityError):
            await Image.from_url(f"http://127.0.0.1:{port1}/start").to_bytes()

        fetched = Image.from_url(
            f"http://127.0.0.1:{port1}/start", allow_private_urls=True
        )
        assert await fetched.dimensions() == (16, 16)
        assert any(b"accept-encoding: identity" in h.lower() for h in seen_heads)
        ssl_1 = await _get_ssl_context()
        ssl_2 = await _get_ssl_context()
        assert ssl_1 is ssl_2
    finally:
        server1.close()
        await server1.wait_closed()

    # 2. Streamed oversized response WITHOUT Content-Length aborts cleanly before buffering
    async def _chunked_bomb_handler(
        _head: bytes, writer: asyncio.StreamWriter
    ) -> None:
        writer.write(
            b"HTTP/1.1 200 OK\r\nContent-Type: image/png\r\nTransfer-Encoding: chunked\r\nConnection: close\r\n\r\n"
        )
        chunk = b"X" * 512
        for _ in range(10):
            try:
                writer.write(f"{len(chunk):x}\r\n".encode("ascii") + chunk + b"\r\n")
                await writer.drain()
            except OSError:
                return
        try:
            writer.write(b"0\r\n\r\n")
            await writer.drain()
        except OSError:
            pass

    server2, port2 = await _serve(_chunked_bomb_handler)
    try:
        with pytest.raises(ImageSourceError, match="exceeds limit"):
            await Image.from_url(
                f"http://127.0.0.1:{port2}/bomb.png", allow_private_urls=True
            ).to_bytes()
    finally:
        server2.close()
        await server2.wait_closed()

    # 3. Stalled server triggers real socket read timeout cleanly
    release_stall = asyncio.Event()

    async def _slow_handler(_head: bytes, writer: asyncio.StreamWriter) -> None:
        writer.write(
            b"HTTP/1.1 200 OK\r\nContent-Type: image/png\r\nContent-Length: 500\r\n\r\n\x89PNG"
        )
        await writer.drain()
        try:
            await asyncio.wait_for(release_stall.wait(), timeout=2.0)
        except TimeoutError:
            pass

    server3, port3 = await _serve(_slow_handler)
    try:
        with pytest.raises(ImageSourceError, match="Failed to fetch"):
            await Image.from_url(
                f"http://127.0.0.1:{port3}/slow.png",
                timeout=0.1,
                allow_private_urls=True,
            ).to_bytes()
    finally:
        release_stall.set()
        server3.close()
        await server3.wait_closed()

    # 4. DNS pinning prevents DNS rebinding: getaddrinfo runs once per hop and
    #    _SsrfPinnedNetworkBackend rejects unpinned/non-public/unix targets and connects via pinned IP.
    backend = _SsrfPinnedNetworkBackend({("pinned.example.test", 80): ("93.184.216.34",)})
    with pytest.raises(ImageSecurityError, match="unpinned"):
        await backend.connect_tcp("unpinned.example.test", 80)
    with pytest.raises(ImageSecurityError, match="non-public"):
        await backend.connect_tcp("127.0.0.1", 80)
    with pytest.raises(ImageSecurityError, match="Unix domain"):
        await backend.connect_unix_socket("/tmp/test.sock")

    server4, port4 = await _serve(_ok_redirect_handler)
    try:
        dns_calls = 0
        loop = asyncio.get_running_loop()

        async def _rebinding_getaddrinfo(
            host: str, port: int, **kwargs: object
        ) -> list[object]:
            nonlocal dns_calls
            dns_calls += 1
            ip_str = "93.184.216.34" if dns_calls == 1 else "127.0.0.1"
            return [(socket.AF_INET, socket.SOCK_STREAM, 6, "", (ip_str, port))]

        connect_targets: list[str] = []
        delegate_cls: type[httpcore.AsyncNetworkBackend] = type(backend._delegate)
        orig_connect_tcp = delegate_cls.connect_tcp

        async def _pinned_spy_connect_tcp(
            self_backend: httpcore.AsyncNetworkBackend,
            host: str,
            port: int,
            timeout: float | None = None,
            local_address: str | None = None,
            socket_options: Iterable[httpcore.SOCKET_OPTION] | None = None,
        ) -> httpcore.AsyncNetworkStream:
            connect_targets.append(host)
            routed_host = "127.0.0.1" if host == "93.184.216.34" else host
            return await orig_connect_tcp(
                self_backend,
                routed_host,
                port,
                timeout=timeout,
                local_address=local_address,
                socket_options=socket_options,
            )

        monkeypatch.setattr(loop, "getaddrinfo", _rebinding_getaddrinfo)
        monkeypatch.setattr(delegate_cls, "connect_tcp", _pinned_spy_connect_tcp)
        pinned_img = Image.from_url(
            f"http://rebind.example.test:{port4}/final.png", timeout=1.0
        )
        assert await pinned_img.dimensions() == (16, 16)
        assert dns_calls == 1
        assert connect_targets == ["93.184.216.34"]

        # Redirect from public host A (/start) to host B (evil-internal) resolving privately is blocked
        async def _redirect_to_evil(head: bytes, writer: asyncio.StreamWriter) -> None:
            writer.write(
                f"HTTP/1.1 302 Found\r\nLocation: http://evil-internal.example.test:{port4}/a.png\r\nContent-Length: 0\r\nConnection: close\r\n\r\n".encode(
                    "ascii"
                )
            )
            await writer.drain()

        async def _redirect_private_dns(
            host: str, port: int, **kwargs: object
        ) -> list[object]:
            if "evil-internal" in host:
                return [(socket.AF_INET, socket.SOCK_STREAM, 6, "", ("10.20.30.40", port))]
            return [(socket.AF_INET, socket.SOCK_STREAM, 6, "", ("93.184.216.34", port))]

        server5, port5 = await _serve(_redirect_to_evil)
        try:
            monkeypatch.setattr(loop, "getaddrinfo", _redirect_private_dns)
            with pytest.raises(ImageSecurityError, match="non-public"):
                await Image.from_url(
                    f"http://public-hop.example.test:{port5}/start", timeout=1.0
                ).to_bytes()
        finally:
            server5.close()
            await server5.wait_closed()
    finally:
        server4.close()
        await server4.wait_closed()


async def test_svg_rejected_exif_gps_stripped_and_production_errors_masked(
    tmp_path: Path,
) -> None:
    create_storage_app(tmp_path)

    # 1. SVG payload fails closed
    with pytest.raises(ImageDecodeError):
        await Image.from_bytes(b'<svg xmlns="http://www.w3.org/2000/svg"></svg>').to_bytes()

    # 2. Symlink inside storage root pointing outside root fails closed
    outside_secret = tmp_path / "outside_secret.png"
    outside_secret.write_bytes(make_solid_png(12, 12))
    symlink_path = tmp_path / "storage" / "public" / "escape.png"
    symlink_path.symlink_to(outside_secret)
    with pytest.raises(ImageSourceError) as sym_exc:
        await Storage.disk("public").image("escape.png").to_bytes()
    assert isinstance(sym_exc.value.__cause__, PathTraversalError)

    # 3. Excessive animated GIF frame count processes safely on single frame 0
    base_frame = PILImage.new("P", (16, 16))
    gif_frames = [base_frame.copy() for _ in range(120)]
    gif_buf = io.BytesIO()
    base_frame.save(gif_buf, format="GIF", save_all=True, append_images=gif_frames)
    base_frame.close()
    for frame in gif_frames:
        frame.close()
    assert await Image.from_bytes(gif_buf.getvalue()).dimensions() == (16, 16)

    # 4. EXIF GPS metadata stripped on encoded output
    exif_jpg = make_exif_jpeg_with_gps(orientation=6)
    encoded_jpg = await Image.from_bytes(exif_jpg).orient().to_jpg().to_bytes()
    with PILImage.open(io.BytesIO(encoded_jpg)) as reopened:
        exif = reopened.getexif()
        assert 34853 not in exif
        assert not exif.get_ifd(0x8825)
        assert 274 not in exif

    # 3. Production ASGI ExceptionHandler masks ImageException details
    app = Application(
        config={"app": {"env": "production", "debug": False}},
        auto_discover_providers=False,
        project_root=tmp_path,
    )
    set_container(app.container)

    @app.get("/secret-fail")
    async def secret_fail() -> dict[str, str]:
        await Image.from_path(tmp_path / "internal_secret_file.png").to_bytes()
        return {"ok": "never"}

    client = TestClient(app)
    res = await client.get("/secret-fail")
    assert res.status_code == 500
    assert res.json() == {"detail": "Internal Server Error"}
    assert "internal_secret_file" not in res.text


async def test_concurrent_shared_upload_and_url_isolation_and_non_blocking() -> None:
    # 1. Shared UploadedFile read concurrently across 20 branched transformations
    png_bytes = make_quadrant_png(40, 40)
    with tempfile.SpooledTemporaryFile(max_size=1024 * 1024) as spool:
        spool.write(png_bytes)
        spool.seek(0)
        uploaded = UploadedFile(spool, "quad.png", "image/png", len(png_bytes))

        try:
            root_img = Image.from_upload(uploaded)
            tasks = [
                root_img.resize(
                    10 + (idx % 5) * 4, 10 + (idx % 5) * 4
                ).to_webp().to_bytes()
                for idx in range(20)
            ]
            results = await asyncio.gather(*tasks)
            assert len(results) == 20
            for idx, data in enumerate(results):
                expected_side = 10 + (idx % 5) * 4
                with PILImage.open(io.BytesIO(data)) as im:
                    assert im.format == "WEBP"
                    assert im.size == (expected_side, expected_side)
        finally:
            await uploaded.close()

    # 2. Shared from_url fetches once under concurrent branches
    fetch_count = 0

    def _handler(_req: object) -> object:
        nonlocal fetch_count
        fetch_count += 1
        return Http.response(png_bytes, status=200)

    with Http.fake(_handler):
        url_root = Image.from_url("https://example.com/shared.png")
        b1, b2, b3 = await asyncio.gather(
            url_root.cover(20, 20).to_png().to_bytes(),
            url_root.cover(30, 30).to_webp().to_bytes(),
            url_root.grayscale().to_jpg().to_bytes(),
        )
        assert fetch_count == 1
        assert len(b1) > 0 and len(b2) > 0 and len(b3) > 0

    # 3. Event loop keeps ticking cleanly while driver intentionally blocks in worker thread
    ticks = 0
    processing_done = False

    async def _ticker() -> None:
        nonlocal ticks
        while not processing_done:
            ticks += 1
            await asyncio.sleep(0.01)

    orig_process = PillowImageDriver.process

    def _blocking_process(
        self: PillowImageDriver,
        raw_bytes: bytes,
        *,
        operations: tuple[ImageOperation, ...],
        target_format: ImageFormatSpec | None,
        quality: int | None,
        default_quality: int,
        max_pixels: int,
        max_dimension: int,
    ) -> EncodedImageResult:
        time.sleep(0.08)
        return orig_process(
            self,
            raw_bytes,
            operations=operations,
            target_format=target_format,
            quality=quality,
            default_quality=default_quality,
            max_pixels=max_pixels,
            max_dimension=max_dimension,
        )

    async def _run_blocking() -> bytes:
        nonlocal processing_done
        try:
            return await Image.from_bytes(png_bytes).resize(40, 40).to_webp().to_bytes()
        finally:
            processing_done = True

    with pytest.MonkeyPatch.context() as mp:
        mp.setattr(PillowImageDriver, "process", _blocking_process)
        await asyncio.gather(_ticker(), _run_blocking())

    assert ticks >= 4


async def test_cancellation_propagates_cleanly() -> None:
    gate = asyncio.Event()

    async def _slow_fetch(_req: object) -> object:
        gate.set()
        await asyncio.sleep(10)
        return Http.response(make_solid_png(10, 10))

    with Http.fake(_slow_fetch):
        task = asyncio.create_task(
            Image.from_url("https://example.com/slow.png").to_bytes()
        )
        await gate.wait()
        task.cancel()
        with pytest.raises(asyncio.CancelledError):
            await task
