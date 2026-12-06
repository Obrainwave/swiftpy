from __future__ import annotations

import asyncio
import hashlib
import io
import json
from pathlib import Path
from typing import Any

import httpx
import pytest

from swiftpy import (
    Application,
    ConnectionException,
    DumpAndDie,
    Http,
    HttpClientManager,
    HttpRequest,
)
from swiftpy.testing.http_client import TestClient


@pytest.mark.asyncio
async def test_all_http_verbs_and_default_json_encoding() -> None:
    seen: list[tuple[str, str, str, bytes]] = []

    def handler(req: httpx.Request) -> httpx.Response:
        seen.append(
            (
                req.method,
                str(req.url),
                req.headers.get("content-type", ""),
                req.content,
            )
        )
        return httpx.Response(200, json={"method": req.method, "name": "Taylor"})

    transport = httpx.MockTransport(handler)
    client = Http.with_options({"transport": transport})

    r_head = await client.head("https://api.test/ping", {"v": 1})
    assert r_head.ok()

    r_get = await client.get("https://api.test/users", {"name": "Taylor", "page": 1})
    assert r_get["name"] == "Taylor"

    r_post = await client.post(
        "https://api.test/users",
        {"name": "Steve", "role": "Network Administrator"},
    )
    assert r_post.json("method") == "POST"

    await client.put("https://api.test/users/1", {"name": "Ada"})
    await client.patch("https://api.test/users/1", {"role": "Lead"})
    await client.delete("https://api.test/users/1", {"reason": "cleanup"})
    await client.send(
        "OPTIONS",
        "https://api.test/users",
        {"query": {"scope": "read"}, "headers": {"X-Custom": "yes"}},
    )

    assert seen[0][0] == "HEAD"
    assert seen[0][1] == "https://api.test/ping?v=1"
    assert seen[1][1] == "https://api.test/users?name=Taylor&page=1"
    assert seen[2][0] == "POST"
    assert "application/json" in seen[2][2]
    assert json.loads(seen[2][3].decode()) == {
        "name": "Steve",
        "role": "Network Administrator",
    }
    assert seen[3][0] == "PUT" and "application/json" in seen[3][2]
    assert seen[4][0] == "PATCH" and "application/json" in seen[4][2]
    assert seen[5][0] == "DELETE" and json.loads(seen[5][3].decode()) == {
        "reason": "cleanup"
    }
    assert seen[6][0] == "OPTIONS" and seen[6][1] == "https://api.test/users?scope=read"


@pytest.mark.asyncio
async def test_form_raw_body_multipart_attach_headers_and_uri_templates(
    tmp_path: Path,
) -> None:
    captured: list[tuple[str, str, dict[str, str], bytes]] = []

    def handler(req: httpx.Request) -> httpx.Response:
        captured.append(
            (
                req.method,
                str(req.url),
                dict(req.headers),
                req.content,
            )
        )
        return httpx.Response(201, json={"ok": True})

    transport = httpx.MockTransport(handler)
    Http.global_options({"transport": transport})

    # 1. URL template + query parameters
    await (
        Http.with_url_parameters(
            {
                "endpoint": "https://swiftpy.dev",
                "page": "docs",
                "version": "0.4.7",
                "topic": "client",
            }
        )
        .with_query_parameters({"lang": "en"})
        .get("{+endpoint}/{page}/{version}/{topic}")
    )
    assert captured[-1][1] == "https://swiftpy.dev/docs/0.4.7/client?lang=en"

    # 2. Form URL-encoded
    await Http.as_form().post(
        "https://api.test/form", {"name": "Sara", "role": "Privacy Consultant"}
    )
    assert (
        captured[-1][2]["content-type"] == "application/x-www-form-urlencoded"
    )
    assert captured[-1][3] == b"name=Sara&role=Privacy+Consultant"

    # 3. Raw body + content type
    await Http.with_body(b"RAW-IMAGE-DATA", "image/jpeg").post(
        "https://api.test/photo"
    )
    assert captured[-1][2]["content-type"] == "image/jpeg"
    assert captured[-1][3] == b"RAW-IMAGE-DATA"

    # 4. Multipart attach with raw bytes + disk stream (asyncio.to_thread) + headers
    sample_file = tmp_path / "photo.jpg"
    sample_file.write_bytes(b"JPEG_BYTES_FROM_DISK")
    with sample_file.open("rb") as fh:
        await (
            Http.attach(
                "attachment",
                b"INLINE_DATA",
                "inline.txt",
                {"Content-Type": "text/plain", "X-Part": "inline"},
            )
            .attach("disk_photo", fh)
            .post("https://api.test/upload", {"caption": "hello"})
        )
    mp_headers = captured[-1][2]
    mp_body = captured[-1][3]
    assert mp_headers["content-type"].startswith("multipart/form-data; boundary=")
    assert b'name="caption"' in mp_body
    assert b"hello" in mp_body
    assert b'name="attachment"; filename="inline.txt"' in mp_body
    assert b"X-Part: inline" in mp_body
    assert b"INLINE_DATA" in mp_body
    assert b'name="disk_photo"; filename="photo.jpg"' in mp_body
    assert b"JPEG_BYTES_FROM_DISK" in mp_body

    # 5. as_multipart() without attachments still encodes multipart/form-data
    await Http.as_multipart().post("https://api.test/mp", {"field": "val"})
    assert captured[-1][2]["content-type"].startswith("multipart/form-data; boundary=")
    assert b'name="field"' in captured[-1][3]

    # 6. Headers: merge, replace_headers, accept, accept_json
    await (
        Http.with_headers({"X-First": "foo", "X-Second": "bar"})
        .with_header("X-First", "baz")
        .accept("application/xml")
        .get("https://api.test/hdrs")
    )
    assert captured[-1][2]["x-first"] == "baz"
    assert captured[-1][2]["x-second"] == "bar"
    assert captured[-1][2]["accept"] == "application/xml"

    await (
        Http.with_headers({"X-Original": "foo"})
        .replace_headers({"X-Replacement": "bar"})
        .accept_json()
        .post("https://api.test/hdrs", {"name": "Taylor"})
    )
    assert "x-original" not in captured[-1][2]
    assert captured[-1][2]["x-replacement"] == "bar"
    assert captured[-1][2]["accept"] == "application/json"


@pytest.mark.asyncio
async def test_basic_digest_and_bearer_auth() -> None:
    seen_auth: list[str | None] = []

    def auth_handler(req: httpx.Request) -> httpx.Response:
        auth_hdr = req.headers.get("authorization")
        seen_auth.append(auth_hdr)
        if req.url.path == "/digest":
            if not auth_hdr or not auth_hdr.startswith("Digest "):
                nonce = hashlib.sha256(b"swiftpy-nonce").hexdigest()[:16]
                return httpx.Response(
                    401,
                    headers={
                        "WWW-Authenticate": (
                            f'Digest realm="swiftpy", nonce="{nonce}", qop="auth"'
                        )
                    },
                )
            return httpx.Response(200, json={"authed": "digest"})
        return httpx.Response(200, json={"auth": auth_hdr})

    Http.global_options({"transport": httpx.MockTransport(auth_handler)})

    r_basic = await Http.with_basic_auth("taylor@example.com", "secret").post(
        "https://api.test/basic"
    )
    assert r_basic.json("auth") == "Basic dGF5bG9yQGV4YW1wbGUuY29tOnNlY3JldA=="

    r_token = await Http.with_token("my-secret-tok").post("https://api.test/token")
    assert r_token.json("auth") == "Bearer my-secret-tok"

    # Switching from basic auth to token clears BasicAuth cleanly
    r_switched = (
        await Http.with_basic_auth("u", "p")
        .with_token("override", token_type="Token")
        .post("https://api.test/token")
    )
    assert r_switched.json("auth") == "Token override"

    # Full 401 Digest challenge-response roundtrip
    r_digest = await Http.with_digest_auth("taylor@example.com", "secret").post(
        "https://api.test/digest"
    )
    assert r_digest.ok()
    assert r_digest.json("authed") == "digest"
    assert seen_auth[-2] is None
    assert seen_auth[-1] is not None and seen_auth[-1].startswith("Digest ")


@pytest.mark.asyncio
async def test_timeouts_clamping_and_connection_exception() -> None:
    captured_timeouts: list[Any] = []

    def slow_or_fail(req: httpx.Request) -> httpx.Response:
        captured_timeouts.append(req.extensions.get("timeout"))
        if "timeout" in str(req.url):
            raise httpx.ReadTimeout("timed out reading response", request=req)
        raise httpx.ConnectError("DNS lookup failed", request=req)

    client = Http.with_options({"transport": httpx.MockTransport(slow_or_fail)})

    with pytest.raises(ConnectionException) as exc_info:
        await client.timeout(3).get("https://api.test/timeout")
    assert exc_info.value.request is not None
    assert isinstance(exc_info.value.__cause__, httpx.ReadTimeout)
    # timeout(3) clamps connect timeout to 3.0s unless connect_timeout() is explicit
    assert captured_timeouts[-1] == {
        "connect": 3.0,
        "read": 3.0,
        "write": 3.0,
        "pool": 3.0,
    }

    with pytest.raises(ConnectionException) as exc_info_2:
        await Http.with_options(
            {"transport": httpx.MockTransport(slow_or_fail)}
        ).timeout(15).connect_timeout(2).get("https://api.test/dns")
    assert isinstance(exc_info_2.value.__cause__, httpx.ConnectError)
    assert captured_timeouts[-1]["connect"] == 2.0
    assert captured_timeouts[-1]["read"] == 15.0


@pytest.mark.asyncio
async def test_dd_and_dump_redacts_secrets_and_stops_before_network(
    capsys: pytest.CaptureFixture[str],
) -> None:
    network_called = 0

    def fail_if_called(req: httpx.Request) -> httpx.Response:
        nonlocal network_called
        network_called += 1
        return httpx.Response(200)

    def add_mw(req: HttpRequest) -> HttpRequest:
        return req.with_header("X-MW", "applied")

    Http.global_request_middleware(add_mw)
    Http.global_options({"transport": httpx.MockTransport(fail_if_called)})

    # dd() must dump redacted snapshot (including middleware headers & multipart body) and halt BEFORE transport
    with pytest.raises(DumpAndDie):
        await (
            Http.dd()
            .with_token("super-secret-bearer")
            .with_header("X-Api-Key", "raw-api-key")
            .attach("file", io.BytesIO(b"hello"), "hello.txt")
            .post("https://user:s3cr3t@api.test/secret", {"password": "pw1"})
        )

    assert network_called == 0
    captured = capsys.readouterr().err
    assert "super-secret-bearer" not in captured
    assert "raw-api-key" not in captured
    assert "s3cr3t" not in captured
    assert "[REDACTED]" in captured
    assert "x-mw" in captured.lower()
    assert "<multipart/form-data" in captured

    # dump() logs redacted snapshot AND proceeds to send
    resp = (
        await Http.dump()
        .with_basic_auth("bob", "secret-pass")
        .post("https://api.test/open", {"password": "pw2", "name": "ok"})
    )
    assert resp.ok()
    assert network_called == 1
    captured_dump = capsys.readouterr().err
    assert "secret-pass" not in captured_dump
    assert "pw2" not in captured_dump
    assert "[REDACTED]" in captured_dump

    # Inside production ASGI app (debug=False), dd() silences stderr AND returns masked 500
    app = Application(
        config={"app": {"env": "production", "debug": False, "key": "base64:" + "A" * 44}},
        debug=False,
        auto_discover_providers=False,
    )

    @app.get("/probe-dd")
    async def probe_dd() -> dict[str, Any]:
        await Http.dd().with_token("prod-token").get("https://api.test/x")
        return {"ok": True}

    async with TestClient(app) as client:
        res = await client.get("/probe-dd")
        res.assert_status(500)
        assert "prod-token" not in res.text
        assert "api.test" not in res.text
    assert capsys.readouterr().err == ""


@pytest.mark.asyncio
async def test_shared_pending_request_concurrent_isolation() -> None:
    def echo_handler(req: httpx.Request) -> httpx.Response:
        return httpx.Response(
            200,
            json={
                "url": str(req.url),
                "req_id": req.headers.get("x-req-id"),
                "base_hdr": req.headers.get("x-shared"),
            },
        )

    shared = (
        Http.base_url("https://api.example.com/v1")
        .with_header("X-Shared", "yes")
        .with_options({"transport": httpx.MockTransport(echo_handler)})
    )

    async def _call(idx: int) -> dict[str, Any]:
        resp = await shared.clone().with_header("X-Req-Id", str(idx)).get(
            f"/items/{idx}", {"idx": idx}
        )
        return dict(resp.json())

    results = await asyncio.gather(*(_call(i) for i in range(30)))
    for i, item in enumerate(results):
        assert item == {
            "url": f"https://api.example.com/v1/items/{i}?idx={i}",
            "req_id": str(i),
            "base_hdr": "yes",
        }


@pytest.mark.asyncio
async def test_auth_and_multipart_security_edge_cases(tmp_path: Path) -> None:
    seen: list[tuple[str | None, bytes, str]] = []

    def handler(req: httpx.Request) -> httpx.Response:
        if req.url.path == "/digest-redirect":
            if not req.headers.get("authorization"):
                return httpx.Response(
                    401,
                    headers={"WWW-Authenticate": 'Digest realm="app", nonce="n1", qop="auth"'},
                )
            return httpx.Response(302, headers={"Location": "https://api.test/digest-final"})
        if req.url.path == "/digest-bad":
            return httpx.Response(
                401,
                headers={"WWW-Authenticate": "Digest malformed-challenge-without-realm"},
            )
        seen.append(
            (
                req.headers.get("authorization"),
                req.content,
                req.headers.get("content-type", ""),
            )
        )
        return httpx.Response(200, json={"ok": True})

    Http.global_options({"transport": httpx.MockTransport(handler)})

    # Empty & colon/unicode basic auth credentials
    await Http.with_basic_auth("", "").get("https://api.test/empty")
    await Http.with_basic_auth("user", "p@ss:wörd").get("https://api.test/special")
    assert seen[0][0] == "Basic Og=="
    assert seen[1][0] is not None and seen[1][0].startswith("Basic ")

    # Digest redirect + malformed digest challenge
    res_redir = await Http.with_digest_auth("u", "p").get("https://api.test/digest-redirect")
    assert res_redir.ok()
    with pytest.raises(ConnectionException):
        await Http.with_digest_auth("u", "p").get("https://api.test/digest-bad")

    # Empty file, repeated same field name, Unicode filename, quoted & traversal-stripped filenames
    await (
        Http.attach("files[]", b"", "empty.bin")
        .attach("files[]", b"second", "résumé.pdf")
        .attach("quote", b"q", 'bad"name.txt')
        .attach("trav", b"t", "../../evil.sh")
        .post("https://api.test/mp")
    )
    mp_body = seen[-1][1]
    assert b'name="files[]"; filename="empty.bin"' in mp_body
    assert b'name="files[]"; filename="r\xc3\xa9sum\xc3\xa9.pdf"' in mp_body
    assert b'name="quote"; filename="bad%22name.txt"' in mp_body
    assert b'name="trav"; filename="evil.sh"' in mp_body
    assert b"../../evil.sh" not in mp_body

    for invalid_fname in ("", ".", "..", "dir/..", "bad\rname.txt"):
        with pytest.raises(ValueError):
            Http.attach("f", b"x", invalid_fname)

    # Closed stream error & caller stream cleanup after transport failure
    closed_buf = io.BytesIO(b"closed")
    closed_buf.close()
    with pytest.raises(ValueError, match="already closed"):
        await Http.with_body(closed_buf, "application/octet-stream").post("https://api.test/c")

    disk_file = tmp_path / "cleanup.bin"
    disk_file.write_bytes(b"payload")
    with (
        disk_file.open("rb") as fh,
        pytest.raises(ConnectionException),
    ):
        await (
            Http.with_options(
                {
                    "transport": httpx.MockTransport(
                        lambda r: (_ for _ in ()).throw(httpx.ConnectError("down", request=r))
                    )
                }
            )
            .attach("file", fh)
            .post("https://api.test/fail")
        )
    assert fh.closed


@pytest.mark.asyncio
async def test_audit_auth_overrides_format_switching_timeouts_fake_digest_and_request_helpers() -> None:
    # 1. Auth overrides: replace_headers, with_header("Authorization"), and request middleware
    seen_auth: list[tuple[str, str | None]] = []
    mw_saw_basic = False

    def auth_echo(req: httpx.Request) -> httpx.Response:
        seen_auth.append((req.url.path, req.headers.get("authorization")))
        return httpx.Response(200, json={"ok": True})

    Http.global_options({"transport": httpx.MockTransport(auth_echo)})

    def inspect_basic(req: HttpRequest) -> HttpRequest:
        nonlocal mw_saw_basic
        mw_saw_basic = req.header("Authorization").startswith("Basic ")
        return req

    await Http.with_basic_auth("alice", "secret").with_request_middleware(inspect_basic).get(
        "https://api.test/mw-sees-basic"
    )
    assert mw_saw_basic

    await Http.with_basic_auth("alice", "secret").replace_headers({"X-Only": "1"}).get(
        "https://api.test/replaced"
    )
    await Http.with_basic_auth("alice", "secret").with_header("Authorization", "Bearer override").get(
        "https://api.test/header-override"
    )
    await (
        Http.with_basic_auth("alice", "secret")
        .with_request_middleware(lambda r: r.with_header("Authorization", "Bearer mw-tok"))
        .get("https://api.test/mw-override")
    )
    assert seen_auth[1] == ("/replaced", None)
    assert seen_auth[2] == ("/header-override", "Bearer override")
    assert seen_auth[3] == ("/mw-override", "Bearer mw-tok")

    # BasicAuth rejects ':' in username; with_token validates scheme & whitespace; header validation rejects \x7f
    with pytest.raises(ValueError, match="':'"):
        Http.with_basic_auth("user:colon", "pass")
    with pytest.raises(ValueError, match="scheme"):
        Http.with_token("abc", "Bearer extra")
    with pytest.raises(ValueError, match="whitespace"):
        Http.with_token("  abc  ")
    with pytest.raises(ValueError, match="whitespace"):
        Http.with_token("abc def", "Bearer")
    with pytest.raises(ValueError, match="control"):
        Http.with_header("X-Bad", "val\x7fbad")
    with pytest.raises(ValueError, match="Invalid HTTP header name"):
        Http.with_header("Bad Name", "val")

    # 2. DigestAuth works end-to-end under Http.fake() without instantiating a real AsyncClient
    mgr = HttpClientManager.get_instance()
    await Http.aclose()
    assert mgr._client is None

    def fake_digest_handler(req: HttpRequest) -> Any:
        if not req.header("Authorization").startswith("Digest "):
            return Http.response(
                "",
                status=401,
                headers={"WWW-Authenticate": 'Digest realm="fake", nonce="n99", qop="auth"'},
            )
        return Http.response({"authed": True}, status=200)

    with Http.fake(fake_digest_handler) as fake:
        r_fake_digest = await Http.with_digest_auth("alice", "pw").get("https://fake.test/digest")
        assert r_fake_digest.ok() and r_fake_digest["authed"] is True
        fake.assert_sent_count(2)
        assert mgr._client is None

    # 3. Switching payload format after with_body() / attach() and preserving content_type() on send(body)
    with Http.fake({"*": Http.response({"ok": True})}) as fake:
        await Http.with_body("raw", "text/plain").as_json().post("https://api.test/sw1", {"k": 1})
        assert fake.recorded[-1][0].is_json()
        assert json.loads(fake.recorded[-1][0].body()) == {"k": 1}

        await Http.with_body("raw", "text/plain").as_form().post("https://api.test/sw2", {"a": "b"})
        assert fake.recorded[-1][0].is_form()
        assert fake.recorded[-1][0].body() == "a=b"

        await Http.with_body("raw", "text/plain").attach("f", b"data", "a.txt").post("https://api.test/sw3")
        assert fake.recorded[-1][0].is_multipart()

        closed_stream = io.BytesIO(b"unused")
        closed_stream.close()
        await Http.attach("f", closed_stream, "x.txt").with_body(b"override", "text/plain").post(
            "https://api.test/sw4"
        )
        assert fake.recorded[-1][0].body() == "override"

        await Http.content_type("application/xml").send("POST", "https://api.test/xml", {"body": "<x/>"})
        assert fake.recorded[-1][0].header("Content-Type") == "application/xml"

    # 4. connect_timeout() overrides global httpx.Timeout, and timeout(None) disables timeout
    seen_timeouts: list[Any] = []

    def _capture_timeout(r: httpx.Request) -> httpx.Response:
        seen_timeouts.append(r.extensions.get("timeout"))
        return httpx.Response(200)

    Http.global_options(
        {
            "transport": httpx.MockTransport(_capture_timeout),
            "timeout": httpx.Timeout(30.0),
        }
    )
    await Http.connect_timeout(2.5).get("https://api.test/ct")
    assert seen_timeouts[-1]["connect"] == 2.5
    assert seen_timeouts[-1]["read"] == 30.0

    await Http.timeout(None).connect_timeout(None).get("https://api.test/none")
    assert seen_timeouts[-1] == {"connect": None, "read": None, "write": None, "pool": None}

    # 5. HttpRequest content-type recomputation, bytearray body, and unread streaming to_debug_dict()
    raw_json = httpx.Request("POST", "https://api.test/r?api_key=SECRET&page=1", json={"x": 1})
    hreq = HttpRequest(raw_json, is_json=True)
    hreq_plain = hreq.with_header("Content-Type", "text/plain")
    assert not hreq_plain.is_json()
    hreq_ba = hreq_plain.with_body(bytearray(b"Authorization: Bearer topsecret123"), "text/plain")
    snap = hreq_ba.to_debug_dict()
    assert "SECRET" not in snap["url"]
    assert "topsecret123" not in snap["body"]
    assert "[REDACTED]" in snap["body"]

    class _SyncStream(httpx.SyncByteStream):
        def __iter__(self) -> Any:
            yield b"chunk"

    unread = HttpRequest(httpx.Request("POST", "https://api.test/stream", stream=_SyncStream()))
    assert unread.to_debug_dict()["body"] == "<unread streaming body>"
