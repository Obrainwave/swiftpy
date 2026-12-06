from __future__ import annotations

import asyncio
import logging
import ssl
from collections.abc import Awaitable, Callable
from typing import Any

import httpx
import pytest

from swiftpy import (
    ConnectionException,
    Http,
    HttpClientManager,
    HttpRequest,
    HttpResponse,
)


@pytest.mark.asyncio
async def test_global_and_per_request_middleware_ordering_sync_and_async() -> None:
    events: list[str] = []

    def handler(req: httpx.Request) -> httpx.Response:
        events.append(f"transport:{req.headers.get('user-agent')}:{req.headers.get('x-req')}")
        return httpx.Response(200, json={"ua": req.headers.get("user-agent")})

    Http.global_options({"transport": httpx.MockTransport(handler)})

    def global_req_mw(req: HttpRequest) -> HttpRequest:
        events.append("global_req")
        return req.with_header("User-Agent", "SwiftPY-App/1.0")

    async def local_req_mw(req: HttpRequest) -> HttpRequest:
        events.append("local_req")
        return req.with_header("X-Req", "per-call")

    async def around_mw(req: HttpRequest, next_handler: Any) -> HttpResponse:
        events.append("around_before")
        res: HttpResponse = await next_handler(req.with_header("X-Around", "1"))
        events.append("around_after")
        return res.with_header("X-Around-Resp", "yes")

    def local_resp_mw(resp: HttpResponse) -> HttpResponse:
        events.append("local_resp")
        return resp.with_header("X-Local-Resp", "1")

    async def global_resp_mw(resp: HttpResponse) -> HttpResponse:
        events.append("global_resp")
        return resp.with_header("X-Finished-At", "2026-12-06")

    Http.global_request_middleware(global_req_mw)
    Http.global_response_middleware(global_resp_mw)

    resp = (
        await Http.with_request_middleware(local_req_mw)
        .with_middleware(around_mw)
        .with_response_middleware(local_resp_mw)
        .get("https://api.test/mw")
    )

    assert events == [
        "global_req",
        "local_req",
        "around_before",
        "transport:SwiftPY-App/1.0:per-call",
        "around_after",
        "local_resp",
        "global_resp",
    ]
    assert resp.header("X-Around-Resp") == "yes"
    assert resp.header("X-Local-Resp") == "1"
    assert resp.header("X-Finished-At") == "2026-12-06"
    assert resp.json("ua") == "SwiftPY-App/1.0"


@pytest.mark.asyncio
async def test_options_allow_redirects_debug_logging_and_ephemeral_cleanup(
    caplog: pytest.LogCaptureFixture,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    def redirect_handler(req: httpx.Request) -> httpx.Response:
        if req.url.path == "/start":
            return httpx.Response(302, headers={"Location": "https://api.test/final"})
        return httpx.Response(200, json={"final": True})

    transport = httpx.MockTransport(redirect_handler)

    # Default follows redirects
    r_follow = await Http.with_options({"transport": transport}).get("https://api.test/start")
    assert r_follow.status() == 200
    assert r_follow.json("final") is True

    # Global option allow_redirects=False stops at 302
    Http.global_options({"transport": transport, "allow_redirects": False})
    r_no_follow = await Http.get("https://api.test/start")
    assert r_no_follow.status() == 302

    # Per-request debug=True logs redacted URL and status
    with caplog.at_level(logging.DEBUG, logger="swiftpy.http.client"):
        await Http.with_options({"debug": True}).with_token("secret-abc").get(
            "https://user:pw@api.test/start"
        )
    assert any("HTTP GET https://[REDACTED]@api.test/start -> 302" in r.message for r in caplog.records)
    assert all("secret-abc" not in r.message and "pw@" not in r.message for r in caplog.records)

    # Unknown / conflicting options fail loudly
    with pytest.raises(ValueError, match="Unsupported HTTP client option"):
        Http.with_options({"bogus_guzzle_flag": True})
    with pytest.raises(ValueError, match="Conflicting"):
        Http.global_options({"allow_redirects": True, "follow_redirects": False})

    # Verify ephemeral client is closed cleanly when transport-level options are overridden
    close_calls = 0
    closed_flags: list[bool] = []
    orig_aexit = httpx.AsyncClient.__aexit__

    async def spy_aexit(
        self: httpx.AsyncClient,
        exc_type: type[BaseException] | None = None,
        exc_val: BaseException | None = None,
        exc_tb: Any = None,
    ) -> None:
        nonlocal close_calls
        close_calls += 1
        await orig_aexit(self, exc_type, exc_val, exc_tb)
        closed_flags.append(self.is_closed)

    monkeypatch.setattr(httpx.AsyncClient, "__aexit__", spy_aexit)
    await Http.with_options({"transport": transport, "verify": True}).get("https://api.test/final")
    assert close_calls == 1
    assert closed_flags == [True]


@pytest.mark.asyncio
async def test_middleware_validation_short_circuit_double_call_body_edit_and_concurrency() -> None:
    def echo(req: httpx.Request) -> httpx.Response:
        return httpx.Response(
            200,
            headers={"X-Upstream": "keep"},
            json={
                "body": req.content.decode("utf-8", errors="replace"),
                "id": req.headers.get("x-cid"),
            },
        )

    Http.global_options({"transport": httpx.MockTransport(echo)})

    # 1. Invalid middleware return types & raised exceptions
    def _not_a_req(_r: HttpRequest) -> str:
        return "not-a-request"

    def _not_a_resp(_r: HttpResponse) -> str:
        return "not-a-response"

    bad_req_mw: Any = _not_a_req
    with pytest.raises(TypeError, match="Request middleware must return an HttpRequest"):
        await Http.with_request_middleware(bad_req_mw).get("https://api.test/bad-req")

    bad_resp_mw: Any = _not_a_resp
    with pytest.raises(TypeError, match="Response middleware must return an HttpResponse"):
        await Http.with_response_middleware(bad_resp_mw).get("https://api.test/bad-resp")

    class _MwError(RuntimeError):
        pass

    def _exploding_mw(_req: HttpRequest) -> HttpRequest:
        raise _MwError("boom")

    with pytest.raises(_MwError):
        await Http.with_request_middleware(_exploding_mw).get("https://api.test/err")

    # 2. Around middleware short-circuiting without calling next_handler
    transport_hits = 0

    def counted_echo(req: httpx.Request) -> httpx.Response:
        nonlocal transport_hits
        transport_hits += 1
        return echo(req)

    Http.global_options({"transport": httpx.MockTransport(counted_echo)})

    async def short_circuit(_req: HttpRequest, _next: Any) -> HttpResponse:
        return Http.response({"cached": True}, status=203)

    r_cached = await Http.with_middleware(short_circuit).get("https://api.test/cache")
    assert r_cached.status() == 203 and r_cached["cached"] is True
    assert transport_hits == 0

    # 3. Around middleware calling next_handler twice (even with multipart body!)
    async def double_call(
        req: HttpRequest,
        next_handler: Callable[[HttpRequest], Awaitable[HttpResponse]],
    ) -> HttpResponse:
        _ = await next_handler(req.with_header("X-Try", "1"))
        return await next_handler(req.with_header("X-Try", "2"))

    r_double = (
        await Http.with_middleware(double_call)
        .attach("f", b"bytes", "a.txt")
        .post("https://api.test/two")
    )
    assert r_double.ok()
    assert transport_hits == 2

    # 4. Request middleware modifying body + response middleware preserving status/body
    Http.global_options({"transport": httpx.MockTransport(echo)})
    res_body_mod = (
        await Http.with_request_middleware(
            lambda r: r.with_body({"signed": True} if False else "signed-payload", "text/plain")
        )
        .with_response_middleware(lambda resp: resp.with_header("X-Preserved", "yes"))
        .post("https://api.test/sign", {"raw": 1})
    )
    assert res_body_mod.status() == 200
    assert res_body_mod.header("X-Preserved") == "yes"
    assert res_body_mod.header("X-Upstream") == "keep"
    assert res_body_mod["body"] == "signed-payload"

    # 5. Concurrent request isolation across middleware & additional option validations
    async def _concurrent_call(cid: int) -> tuple[str | None, str]:
        def _tag(r: HttpRequest, c: int = cid) -> HttpRequest:
            return r.with_header("X-Cid", str(c))

        resp = await Http.with_request_middleware(_tag).get("https://api.test/cid")
        return resp.json("id"), resp.header("X-Upstream")

    out = await asyncio.gather(*(_concurrent_call(i) for i in range(15)))
    assert out == [(str(i), "keep") for i in range(15)]

    # Additional option allowlist checks
    validated_opts = Http.with_options(
        {
            "max_redirects": 5,
            "http2": False,
            "trust_env": False,
            "cookies": {"session": "abc"},
            "verify": ssl.create_default_context(),
            "limits": httpx.Limits(max_connections=10),
        }
    )
    assert validated_opts is not None
    with pytest.raises(ValueError, match="negative"):
        Http.with_options({"max_redirects": -1})
    with pytest.raises(TypeError, match="cookies"):
        Http.with_options({"cookies": ["invalid"]})


@pytest.mark.asyncio
async def test_stateless_cookie_isolation_cross_origin_header_stripping_and_redirect_schemes(
    caplog: pytest.LogCaptureFixture,
) -> None:
    # 1. Shared pool MUST NOT leak Set-Cookie headers across unrelated requests
    seen_cookies: list[tuple[str, str | None]] = []

    def cookie_handler(req: httpx.Request) -> httpx.Response:
        seen_cookies.append((req.url.path, req.headers.get("cookie")))
        if req.url.path == "/login":
            return httpx.Response(200, text="ok", headers={"Set-Cookie": "session=USER_A_SECRET; Path=/"})
        return httpx.Response(200, text="me")

    Http.global_options({"transport": httpx.MockTransport(cookie_handler)})
    await Http.get("https://api.example.test/login")
    await Http.get("https://api.example.test/me")
    assert seen_cookies == [("/login", None), ("/me", None)]

    # 2. Global httpx.Cookies option is cloned defensively per request
    shared_jar = httpx.Cookies()
    shared_jar.set("theme", "dark")
    Http.global_options({"cookies": shared_jar})
    shared_jar.set("mutated_later", "leak")

    opts1 = HttpClientManager.get_instance().global_options()
    opts2 = HttpClientManager.get_instance().global_options()
    assert opts1["cookies"] is not opts2["cookies"]
    assert opts1["cookies"].get("mutated_later") is None

    # 3. Cross-origin and HTTPS->HTTP downgrade redirects strip custom credential headers too
    redir_seen: list[tuple[str, str | None, str | None, str | None]] = []

    def redir_handler(req: httpx.Request) -> httpx.Response:
        redir_seen.append(
            (
                str(req.url),
                req.headers.get("authorization"),
                req.headers.get("x-api-key"),
                req.headers.get("x-auth-token"),
            )
        )
        if req.url.host == "api.a.test" and req.url.path == "/cross":
            return httpx.Response(302, headers={"Location": "https://evil.b.test/steal"})
        if req.url.host == "api.a.test" and req.url.scheme == "https" and req.url.path == "/down":
            return httpx.Response(302, headers={"Location": "http://api.a.test/plain"})
        return httpx.Response(200, text="ok")

    Http.reset_globals()
    Http.global_options({"transport": httpx.MockTransport(redir_handler)})
    await (
        Http.with_token("BEARER_SECRET")
        .with_headers({"X-API-Key": "KEY123", "X-Auth-Token": "AUTH456"})
        .get("https://api.a.test/cross")
    )
    await (
        Http.with_token("BEARER_SECRET")
        .with_headers({"X-API-Key": "KEY123", "X-Auth-Token": "AUTH456"})
        .get("https://api.a.test/down")
    )
    assert redir_seen[1] == ("https://evil.b.test/steal", None, None, None)
    assert redir_seen[3] == ("http://api.a.test/plain", None, None, None)

    # 4. Non-HTTP(S) redirects (ftp, gopher, file) fail immediately without reaching target transport
    for bad_target in ("ftp://evil.test/x", "gopher://evil.test/1", "file:///etc/passwd"):
        hops = 0

        def bad_redir(req: httpx.Request, target: str = bad_target) -> httpx.Response:
            nonlocal hops
            hops += 1
            return httpx.Response(302, headers={"Location": target})

        with pytest.raises(ConnectionException, match="Unsupported URL scheme"):
            await Http.with_options({"transport": httpx.MockTransport(bad_redir)}).get(
                "https://api.a.test/start"
            )
        assert hops == 1

    # 5. debug=True redacts sensitive query parameters
    with caplog.at_level(logging.DEBUG, logger="swiftpy.http.client"):
        await Http.with_options({"debug": True}).get(
            "https://api.a.test/plain?api_key=TOPSECRET&page=2"
        )
    assert any("api_key=[REDACTED]" in r.message and "page=2" in r.message for r in caplog.records)
    assert all("TOPSECRET" not in r.message for r in caplog.records)
