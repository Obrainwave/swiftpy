from __future__ import annotations

import asyncio
import importlib
from typing import Any

import httpx
import pytest

import config.http as cfg_http
from swiftpy import (
    Application,
    ConnectionException,
    Http,
    HttpClientManager,
    HttpRequest,
    HttpResponse,
    PendingRequest,
    RequestException,
    ServiceProvider,
)
from swiftpy.core.config import Config
from swiftpy.core.container import bind_container
from swiftpy.testing.http_client import TestClient


def _dynamic_macro(name: str) -> Any:
    """Resolve a runtime-registered Http macro via ``_HttpFacadeMeta.__getattr__``."""
    return getattr(Http, name)


class _AppAProvider(ServiceProvider):
    def register(self) -> None:
        pass

    def boot(self) -> None:
        Http.macro(
            "github",
            lambda: Http.with_headers({"X-App": "AppA"}).base_url("https://github.com"),
        )
        Http.global_request_middleware(
            lambda req: req.with_header("X-Global-Source", "AppA")
        )
        Http.global_options(
            {
                "transport": httpx.MockTransport(
                    lambda req: httpx.Response(
                        200,
                        json={
                            "url": str(req.url),
                            "x_app": req.headers.get("x-app"),
                            "x_src": req.headers.get("x-global-source"),
                        },
                    )
                )
            }
        )
        RequestException.truncate_at(32)


class _AppBProvider(ServiceProvider):
    def register(self) -> None:
        pass

    def boot(self) -> None:
        Http.macro(
            "github",
            lambda: Http.with_headers({"X-App": "AppB"}).base_url("https://api.github.com"),
        )


@pytest.mark.asyncio
async def test_macros_and_multi_application_container_isolation() -> None:
    app_a = Application(auto_discover_providers=False, providers=[_AppAProvider])
    app_b = Application(auto_discover_providers=False, providers=[_AppBProvider])

    # Boot App A *after* creating App B to verify boot() binds App A's container cleanly
    app_a.boot()
    app_b.boot()

    @app_a.get("/gh")
    async def gh_a() -> dict[str, Any]:
        res = await _dynamic_macro("github")().get("/swiftpy")
        return dict(res.json())

    @app_b.get("/inspect")
    async def inspect_b() -> dict[str, Any]:
        mgr = HttpClientManager.get_instance()
        return {
            "has_github": Http.has_macro("github"),
            "global_mw_count": len(mgr.global_request_middlewares()),
            "truncation": RequestException.truncation_length(),
            "has_global_transport": "transport" in mgr.global_options(),
        }

    async with TestClient(app_a) as client_a:
        res_a = await client_a.get("/gh")
        res_a.assert_ok()
        res_a.assert_json(
            {
                "url": "https://github.com/swiftpy",
                "x_app": "AppA",
                "x_src": "AppA",
            }
        )

    async with TestClient(app_b) as client_b:
        res_b = await client_b.get("/inspect")
        res_b.assert_ok()
        res_b.assert_json(
            {
                "has_github": True,
                "global_mw_count": 0,
                "truncation": 120,
                "has_global_transport": False,
            }
        )

    with bind_container(app_a.container):
        assert RequestException.truncation_length() == 32
        assert Http.has_macro("github")
        Http.flush_macros()
        assert not Http.has_macro("github")


@pytest.mark.asyncio
async def test_macro_validation_and_parameterized_macros() -> None:
    Http.global_options(
        {
            "transport": httpx.MockTransport(
                lambda req: httpx.Response(
                    200,
                    json={
                        "url": str(req.url),
                        "auth": req.headers.get("authorization"),
                    },
                )
            )
        }
    )

    def _service_macro(token: str) -> PendingRequest:
        return Http.with_token(token).base_url("https://service.test/v2")

    Http.macro("service", _service_macro)
    res = await _dynamic_macro("service")("tok-123").get("/orders")
    assert res.json("url") == "https://service.test/v2/orders"
    assert res.json("auth") == "Bearer tok-123"

    res_explicit = await Http.call_macro("service", "tok-456").get("/me")
    assert res_explicit.json("auth") == "Bearer tok-456"

    with pytest.raises(AttributeError):
        _ = _dynamic_macro("nonexistent_macro")

    for invalid_name in ("_private", "__dunder__", "123bad", "with-dash", "get", "pool", "class", "async", "mro"):
        with pytest.raises(ValueError):
            Http.macro(invalid_name, lambda: Http.accept_json())


@pytest.mark.asyncio
async def test_framework_service_provider_shutdown_closes_http_pool() -> None:
    app = Application(auto_discover_providers=False)
    mgr = app.container.resolve(HttpClientManager)

    await app.startup()
    client = mgr.get_client()
    assert not client.is_closed

    await app.shutdown()
    assert client.is_closed

    # Lazily creates a fresh pool if invoked again after shutdown
    recreated = mgr.get_client()
    assert recreated is not client
    assert not recreated.is_closed
    await mgr.aclose()


@pytest.mark.asyncio
async def test_http_request_immutable_wrappers() -> None:
    raw = httpx.Request("POST", "https://api.test/items", json={"a": 1})
    req = HttpRequest(raw, is_json=True)
    req2 = req.with_header("X-Trace", "123").with_headers({"X-Env": "dev"})
    assert not req.has_header("X-Trace")
    assert req2.header("x-trace") == "123"
    assert req2.header("x-env") == "dev"
    assert req2.data() == {"a": 1}

    req3 = req2.without_header("X-Trace")
    assert not req3.has_header("X-Trace")
    assert req2.has_header("X-Trace")


class _ConcurrentAppProvider(ServiceProvider):
    def __init__(
        self,
        container: Any,
        *,
        label: str,
        trunc_limit: int,
        follow: bool,
    ) -> None:
        super().__init__(container)
        self._label = label
        self._trunc_limit = trunc_limit
        self._follow = follow

    def register(self) -> None:
        pass

    def boot(self) -> None:
        label = self._label

        def _transport_handler(req: httpx.Request) -> httpx.Response:
            if req.url.path == "/redir":
                return httpx.Response(302, headers={"Location": f"https://{label}.test/final"})
            if req.url.path == "/fail":
                return httpx.Response(500, text=f"{label}-" + ("X" * 100))
            return httpx.Response(
                200,
                json={
                    "app": label,
                    "req_mw": req.headers.get("x-app-req"),
                    "macro_hdr": req.headers.get("x-macro"),
                    "url": str(req.url),
                },
            )

        Http.macro(
            "svc",
            lambda: Http.with_header("X-Macro", label).base_url(f"https://{label}.test"),
        )
        Http.global_request_middleware(lambda r: r.with_header("X-App-Req", label))
        Http.global_response_middleware(
            lambda resp: resp.with_header("X-App-Resp", label)
        )
        Http.global_options(
            {
                "transport": httpx.MockTransport(_transport_handler),
                "allow_redirects": self._follow,
            }
        )
        RequestException.truncate_at(self._trunc_limit)


@pytest.mark.asyncio
async def test_concurrent_multi_application_isolation() -> None:
    app_a = Application(auto_discover_providers=False)
    app_b = Application(auto_discover_providers=False)

    with bind_container(app_a.container):
        _ConcurrentAppProvider(app_a.container, label="alpha", trunc_limit=12, follow=True).boot()
    with bind_container(app_b.container):
        _ConcurrentAppProvider(app_b.container, label="beta", trunc_limit=40, follow=False).boot()

    for app in (app_a, app_b):
        @app.get("/check")
        async def check_route() -> dict[str, Any]:
            await asyncio.sleep(0.005)
            svc_macro = _dynamic_macro("svc")
            r_ok = await svc_macro().get("/items")
            r_redir = await svc_macro().get("/redir")
            r_fail = await svc_macro().get("/fail")
            exc = r_fail.to_exception()
            return {
                "app": r_ok.json("app"),
                "req_mw": r_ok.json("req_mw"),
                "resp_mw": r_ok.header("X-App-Resp"),
                "macro_hdr": r_ok.json("macro_hdr"),
                "redir_status": r_redir.status(),
                "exc_msg": str(exc),
            }

    async with TestClient(app_a) as client_a, TestClient(app_b) as client_b:
        calls = [
            client_a.get("/check") if i % 2 == 0 else client_b.get("/check")
            for i in range(20)
        ]
        responses = await asyncio.gather(*calls)

    for i, res in enumerate(responses):
        res.assert_ok()
        payload = res.json()
        if i % 2 == 0:
            assert payload["app"] == "alpha"
            assert payload["req_mw"] == "alpha"
            assert payload["resp_mw"] == "alpha"
            assert payload["macro_hdr"] == "alpha"
            assert payload["redir_status"] == 200
            assert "alpha-XXXXXX" in payload["exc_msg"]
            assert "alpha-XXXXXXX" not in payload["exc_msg"]
        else:
            assert payload["app"] == "beta"
            assert payload["req_mw"] == "beta"
            assert payload["resp_mw"] == "beta"
            assert payload["macro_hdr"] == "beta"
            assert payload["redir_status"] == 302
            assert "beta-" + ("X" * 35) in payload["exc_msg"]
            assert "beta-" + ("X" * 36) not in payload["exc_msg"]


@pytest.mark.asyncio
async def test_macro_replacement_custom_return_errors_and_client_lifecycle() -> None:
    # 1. Macro replacement, non-PendingRequest return, and raising macro
    def _greet_hello(name: str) -> str:
        return f"hello {name}"

    def _greet_hi(name: str) -> str:
        return f"hi {name}"

    Http.macro("greet", _greet_hello)
    assert _dynamic_macro("greet")("world") == "hello world"
    Http.macro("greet", _greet_hi)
    assert _dynamic_macro("greet")("world") == "hi world"

    class _MacroBoomError(RuntimeError):
        pass

    Http.macro("broken", lambda: (_ for _ in ()).throw(_MacroBoomError("macro failed")))
    with pytest.raises(_MacroBoomError):
        _dynamic_macro("broken")()

    # 2. Default timeouts (30.0s / 10.0s) & per-request override of global options
    seen_timeouts: list[Any] = []
    seen_clients: list[int] = []

    def inspect_handler(req: httpx.Request) -> httpx.Response:
        seen_timeouts.append(req.extensions.get("timeout"))
        return httpx.Response(200, json={"ok": True})

    mgr = HttpClientManager.get_instance()
    Http.global_options({"transport": httpx.MockTransport(inspect_handler), "timeout": 12.0})
    c1 = mgr.get_client()
    seen_clients.append(id(c1))

    await Http.get("https://life.test/default-global")
    assert seen_timeouts[-1]["read"] == 12.0
    assert seen_timeouts[-1]["connect"] == 10.0

    await Http.timeout(2.5).get("https://life.test/override")
    assert seen_timeouts[-1]["read"] == 2.5
    assert seen_timeouts[-1]["connect"] == 2.5
    assert id(mgr.get_client()) == seen_clients[0]

    # Transport replacement retires previous owned client cleanly and closes on aclose()
    Http.global_options({"transport": httpx.MockTransport(inspect_handler)})
    c2 = mgr.get_client()
    assert c2 is not c1
    await Http.aclose()
    assert c1.is_closed and c2.is_closed

    # Idempotent repeated aclose() and pool recovery after exceptions & cancellations
    await Http.aclose()
    await Http.aclose()

    def flaky_or_cancel(req: httpx.Request) -> httpx.Response:
        if req.url.path == "/conn":
            raise httpx.ConnectError("down", request=req)
        return httpx.Response(200, json={"recovered": True})

    Http.global_options({"transport": httpx.MockTransport(flaky_or_cancel)})
    with pytest.raises(ConnectionException):
        await Http.get("https://life.test/conn")
    r_ok = await Http.get("https://life.test/ok")
    assert r_ok["recovered"] is True
    assert not mgr.get_client().is_closed

    # Keep HttpResponse import exercised
    _ = HttpResponse


@pytest.mark.asyncio
async def test_manager_lifecycle_config_validation_external_client_and_env_parsing(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    # 1. Provider.register() binds container so register()-time macros belong to the app
    class _RegisterMacroProvider(ServiceProvider):
        def register(self) -> None:
            Http.macro("from_register", lambda: Http.base_url("https://reg.test"))

    app = Application(auto_discover_providers=False, providers=[_RegisterMacroProvider])
    with bind_container(app.container):
        assert Http.has_macro("from_register")

    # 2. App shutdown closes app's HttpClientManager without closing standalone fallback
    standalone_mgr = HttpClientManager()
    HttpClientManager.set_instance(standalone_mgr)
    standalone_client = standalone_mgr.get_client()
    app_mgr = app.container.resolve(HttpClientManager)
    await app.startup()
    app_client = app_mgr.get_client()
    await app.shutdown()
    assert app_client.is_closed
    assert not standalone_client.is_closed
    await standalone_mgr.aclose()

    # 3. Repeated global_options updates close retired idle clients without accumulation
    mgr = HttpClientManager()
    created: list[httpx.AsyncClient] = []
    for i in range(5):
        created.append(mgr.get_client())
        mgr.set_global_options({"max_redirects": 10 + i})
    await asyncio.sleep(0.01)
    assert len(mgr._retired_clients) == 0
    assert all(c.is_closed for c in created)
    await mgr.aclose()

    # 4. Explicit global connect_timeout is NOT clamped to total timeout
    mgr_timeout = HttpClientManager()
    mgr_timeout.set_global_options({"timeout": 5.0, "connect_timeout": 12.0})
    kwargs = mgr_timeout._build_client_kwargs(mgr_timeout.global_options())
    assert kwargs["timeout"].connect == 12.0
    assert kwargs["timeout"].read == 5.0
    await mgr_timeout.aclose()

    # 5. Strict config validation for follow_redirects & verify
    bad_follow_mgr = HttpClientManager(config=Config({"http": {"client": {"follow_redirects": "false"}}}))
    with pytest.raises(TypeError, match="follow_redirects"):
        _ = bad_follow_mgr.default_follow_redirects

    bad_verify_int = HttpClientManager(config=Config({"http": {"client": {"verify": 0}}}))
    with pytest.raises(TypeError, match="verify"):
        _ = bad_verify_int.default_verify

    bad_verify_empty = HttpClientManager(config=Config({"http": {"client": {"verify": "   "}}}))
    with pytest.raises(ValueError, match="verify"):
        _ = bad_verify_empty.default_verify

    # 6. External injected client raises when closed and rejects transport-level global_options
    ext = httpx.AsyncClient()
    ext_mgr = HttpClientManager(client=ext)
    with pytest.raises(RuntimeError, match="external"):
        ext_mgr.set_global_options({"max_redirects": 5})
    await ext.aclose()
    with pytest.raises(RuntimeError, match="closed"):
        ext_mgr.get_client()

    # 7. config/http.py preserves CA bundle path in HTTP_CLIENT_VERIFY and handles whitespace/truncation
    monkeypatch.setenv("HTTP_CLIENT_VERIFY", "/etc/ssl/certs/ca-bundle.crt")
    monkeypatch.setenv("HTTP_CLIENT_TIMEOUT", "   ")
    monkeypatch.setenv("HTTP_CLIENT_TRUNCATE_EXCEPTIONS_AT", "none")
    try:
        importlib.reload(cfg_http)
        assert cfg_http.CONFIG["client"]["verify"] == "/etc/ssl/certs/ca-bundle.crt"
        assert cfg_http.CONFIG["client"]["timeout"] == 30.0
        assert cfg_http.CONFIG["client"]["truncate_exceptions_at"] is None
    finally:
        monkeypatch.delenv("HTTP_CLIENT_VERIFY", raising=False)
        monkeypatch.delenv("HTTP_CLIENT_TIMEOUT", raising=False)
        monkeypatch.delenv("HTTP_CLIENT_TRUNCATE_EXCEPTIONS_AT", raising=False)
        importlib.reload(cfg_http)
