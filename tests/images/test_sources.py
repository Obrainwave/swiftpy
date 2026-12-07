from __future__ import annotations

import base64
import io
import tempfile
from pathlib import Path

import pytest
from PIL import Image as PILImage

from swiftpy import (
    Http,
    Image,
    ImageDecodeError,
    ImageSecurityError,
    ImageSourceError,
    Request,
    Storage,
    TestClient,
    UploadedFile,
    json_response,
    storage_path,
)
from swiftpy.filesystem.exceptions import DiskNotFoundError, PathTraversalError
from swiftpy.http.client.exceptions import ConnectionException
from tests.images.conftest import (
    build_multipart_body,
    create_storage_app,
    make_jpeg,
    make_png_bomb_header,
    make_solid_png,
)


async def test_from_bytes_supports_bytes_bytearray_memoryview_and_rejects_invalid() -> None:
    png = make_solid_png(24, 18)

    for payload in (png, bytearray(png), memoryview(png)):
        img = Image.from_bytes(payload)
        assert await img.dimensions() == (24, 18)
        assert await img.mime_type() == "image/png"

    with pytest.raises(ImageSourceError, match="empty"):
        Image.from_bytes(b"")

    with pytest.raises(TypeError, match="bytes-like"):
        Image.from_bytes("not-bytes")  # type: ignore[arg-type]


async def test_from_base64_raw_and_data_uri_and_validation() -> None:
    png = make_solid_png(16, 12)
    b64 = base64.b64encode(png).decode("ascii")
    wrapped_b64 = f"  {b64[:12]}\n{b64[12:]}  "

    assert await Image.from_base64(wrapped_b64).dimensions() == (16, 12)
    assert (
        await Image.from_base64(f"data:image/png;base64,{b64}").dimensions()
        == (16, 12)
    )
    assert (
        await Image.from_base64(
            f"data:image/png;charset=utf-8;base64,{b64}"
        ).dimensions()
        == (16, 12)
    )

    for bad in ("", "   ", "not-valid-base64!!!", "data:image/png", "data:image/png,abc"):
        with pytest.raises(ImageDecodeError):
            Image.from_base64(bad)

    svg_b64 = base64.b64encode(b"<svg></svg>").decode("ascii")
    with pytest.raises(ImageDecodeError, match="media type"):
        Image.from_base64(f"data:image/svg+xml;base64,{svg_b64}")

    html_b64 = base64.b64encode(b"<h1>xss</h1>").decode("ascii")
    with pytest.raises(ImageDecodeError, match="media type"):
        Image.from_base64(f"data:text/html;base64,{html_b64}")

    # Mismatched MIME prefix with valid raster JPEG delegates safely to image decoder
    jpg_b64 = base64.b64encode(make_jpeg(20, 14)).decode("ascii")
    mismatched = Image.from_base64(f"data:image/png;base64,{jpg_b64}")
    assert await mismatched.dimensions() == (20, 14)

    # Corrupted bytes, truncated PNG/JPEG, and bomb data URI fail cleanly on materialization
    with pytest.raises(ImageDecodeError):
        await Image.from_bytes(b"definitely-not-an-image").to_bytes()
    with pytest.raises(ImageDecodeError):
        await Image.from_bytes(png[:12]).to_bytes()
    with pytest.raises(ImageDecodeError):
        await Image.from_bytes(make_jpeg(24, 24)[:24]).to_bytes()

    bomb_b64 = base64.b64encode(make_png_bomb_header(30_000, 30_000)).decode("ascii")
    with pytest.raises(ImageSecurityError):
        await Image.from_base64(f"data:image/png;base64,{bomb_b64}").to_bytes()

    # Large Base64 payload (> 64 KiB) decodes lazily off-loop and obeys active app limits
    noisy = PILImage.effect_noise((220, 220), 40.0).convert("RGB")
    big_buf = io.BytesIO()
    noisy.save(big_buf, format="PNG")
    noisy.close()
    big_b64 = base64.b64encode(big_buf.getvalue()).decode("ascii")
    assert len(big_b64) > 65_536
    lazy_big = Image.from_base64(big_b64)
    assert await lazy_big.dimensions() == (220, 220)


async def test_from_path_with_str_and_storage_path_helper(tmp_path: Path) -> None:
    create_storage_app(tmp_path)
    target = storage_path("app/avatars/photo.jpg")
    target.parent.mkdir(parents=True, exist_ok=True)
    target.write_bytes(make_jpeg(64, 48))

    img_from_path_obj = Image.from_path(target)
    img_from_str = Image.from_path(str(target))
    assert await img_from_path_obj.dimensions() == (64, 48)
    assert await img_from_str.mime_type() == "image/jpeg"

    with pytest.raises(ImageSecurityError, match="null byte"):
        Image.from_path("avatar\x00.jpg")

    with pytest.raises(ImageSourceError, match="empty"):
        Image.from_path("   ")

    with pytest.raises(ImageSourceError):
        await Image.from_path(tmp_path / "missing.png").to_bytes()

    with pytest.raises(ImageSourceError, match="regular file"):
        await Image.from_path(tmp_path).to_bytes()


async def test_from_url_with_http_fake_and_error_handling() -> None:
    jpg = make_jpeg(50, 30)
    with Http.fake(
        {
            "https://cdn.example.com/photo.jpg": Http.response(
                jpg, status=200, headers={"Content-Type": "image/jpeg"}
            ),
            "https://cdn.example.com/missing.jpg": Http.response(b"Not Found", status=404),
            "https://cdn.example.com/timeout.jpg": ConnectionException("Timed out"),
        }
    ) as fake:
        img = Image.from_url(
            "https://cdn.example.com/photo.jpg",
            timeout=5.0,
            headers={"X-Custom": "swiftpy"},
        )
        assert await img.dimensions() == (50, 30)
        assert await img.mime_type() == "image/jpeg"
        fake.assert_sent(lambda req: req.header("X-Custom") == "swiftpy")

        with pytest.raises(ImageSourceError, match="404"):
            await Image.from_url("https://cdn.example.com/missing.jpg").to_bytes()

        with pytest.raises(ImageSourceError, match="Timed out"):
            await Image.from_url("https://cdn.example.com/timeout.jpg").to_bytes()

    with pytest.raises(ValueError, match="http"):
        Image.from_url("file:///etc/passwd")

    with pytest.raises(ValueError, match="CR or LF|control characters"):
        Image.from_url("https://example.com/ok.jpg", headers={"X-Bad": "a\r\nb"})


async def test_request_image_from_upload_and_file_preservation(tmp_path: Path) -> None:
    app = create_storage_app(tmp_path)

    @app.post("/avatar")
    async def upload_avatar(request: Request) -> object:
        await request.validate({"avatar": ["nullable", "image"]})
        img = await request.image("avatar")
        if img is None:
            return json_response({"present": False})

        transformed = img.cover(32, 32).to_webp()
        uploaded = transformed.file()
        assert isinstance(uploaded, UploadedFile)
        out_bytes = await transformed.to_bytes()
        # Cursor on underlying UploadedFile is restored cleanly after reading
        assert await uploaded.read(4) == b"\x89PNG"
        return json_response(
            {
                "present": True,
                "filename": uploaded.filename,
                "same_file": img.file() is uploaded,
                "dims": await transformed.dimensions(),
                "mime": await transformed.mime_type(),
                "byte_len": len(out_bytes),
            }
        )

    client = TestClient(app)

    png_bytes = make_solid_png(80, 60)
    headers, body = build_multipart_body(
        files={"avatar": ("avatar.png", "image/png", png_bytes)}
    )
    res = await client.post("/avatar", data=body, headers=headers)
    assert res.status_code == 200
    payload = res.json()
    byte_len = payload.pop("byte_len")
    assert isinstance(byte_len, int) and byte_len > 0
    assert payload == {
        "present": True,
        "filename": "avatar.png",
        "same_file": True,
        "dims": [32, 32],
        "mime": "image/webp",
    }

    # Empty browser file input (filename="") yields None
    empty_headers, empty_body = build_multipart_body(
        files={"avatar": ("", "application/octet-stream", b"")},
        fields={"note": "skip"},
    )
    empty_res = await client.post("/avatar", data=empty_body, headers=empty_headers)
    assert empty_res.status_code == 200
    assert empty_res.json() == {"present": False}

    # Missing upload yields None
    missing_res = await client.post("/avatar", json={})
    assert missing_res.status_code == 200
    assert missing_res.json() == {"present": False}


async def test_from_upload_rejects_closed_or_invalid_objects() -> None:
    with tempfile.SpooledTemporaryFile(max_size=1024) as spool:
        spool.write(make_solid_png(10, 10))
        spool.seek(0)
        uploaded = UploadedFile(spool, "pic.png", "image/png", size=100)
        await uploaded.close()

        with pytest.raises(ImageSourceError, match="closed"):
            Image.from_upload(uploaded)

    with pytest.raises(TypeError, match="UploadedFile"):
        Image.from_upload(io.BytesIO(b"abc"))  # type: ignore[arg-type]


async def test_upload_non_zero_offset_and_close_ownership_lifecycle() -> None:
    raw_png = make_solid_png(40, 20, (10, 100, 200, 255))

    # 1. Closing upload BEFORE first materialization raises ImageSourceError
    with tempfile.SpooledTemporaryFile(max_size=1024 * 1024) as spool_early:
        spool_early.write(raw_png)
        spool_early.seek(0)
        early_upload = UploadedFile(spool_early, "early.png", "image/png", len(raw_png))
        lazy_img = Image.from_upload(early_upload).cover(16, 16)
        await early_upload.close()
        with pytest.raises(ImageSourceError, match="closed"):
            await lazy_img.to_bytes()

    # 2. Upload stream initially past byte 0 seeks back safely, then closing AFTER
    #    materialization leaves cached derived branches usable.
    with tempfile.SpooledTemporaryFile(max_size=1024 * 1024) as spool:
        spool.write(raw_png)
        spool.seek(0)
        uploaded = UploadedFile(spool, "offset.png", "image/png", len(raw_png))
        _partial_read = await uploaded.read(16)

        root = Image.from_upload(uploaded)
        assert await root.dimensions() == (40, 20)
        # Underlying stream cursor restored to 0 for caller reuse
        assert await uploaded.read(4) == b"\x89PNG"

        await uploaded.close()
        branch_webp = await root.cover(20, 20).to_webp().to_bytes()
        branch_jpg = await root.grayscale().to_jpg().to_bytes()
        assert len(branch_webp) > 0 and len(branch_jpg) > 0
        with PILImage.open(io.BytesIO(branch_webp)) as reopened:
            assert reopened.size == (20, 20)


async def test_from_storage_and_storage_disk_image_integration(tmp_path: Path) -> None:
    create_storage_app(tmp_path)
    await Storage.put("defaults/logo.png", make_solid_png(22, 14))
    await Storage.disk("public").put("avatars/photo.jpg", make_jpeg(90, 45))

    default_img = Storage.image("defaults/logo.png")
    assert await default_img.dimensions() == (22, 14)

    from_storage_img = Image.from_storage("avatars/photo.jpg", disk="public")
    from_disk_img = Storage.disk("public").image("avatars/photo.jpg")
    assert await from_storage_img.dimensions() == (90, 45)
    assert await from_disk_img.dimensions() == (90, 45)

    # On-demand prefixed disk works via disk.image()
    prefixed_root = tmp_path / "custom_root"
    prefixed_root.mkdir()
    custom_disk = Storage.build(
        {"driver": "local", "root": str(prefixed_root), "prefix": "tenant_a"},
        name="custom_tenant",
    )
    await custom_disk.put("banner.png", make_solid_png(120, 40))
    custom_img = custom_disk.image("banner.png")
    assert await custom_img.dimensions() == (120, 40)

    # Traversal rejected eagerly
    with pytest.raises(PathTraversalError):
        Image.from_storage("../secret.jpg", disk="public")

    # Missing file and nonexistent disk fail cleanly
    with pytest.raises(ImageSourceError):
        await Image.from_storage("avatars/missing.jpg", disk="public").to_bytes()
    with pytest.raises(DiskNotFoundError):
        await Image.from_storage("avatars/photo.jpg", disk="missing_disk").to_bytes()

    # Check decoded pixel integrity via Pillow
    raw_webp = await from_disk_img.cover(30, 30).to_webp().to_bytes()
    with PILImage.open(io.BytesIO(raw_webp)) as reopened:
        assert reopened.format == "WEBP"
        assert reopened.size == (30, 30)
