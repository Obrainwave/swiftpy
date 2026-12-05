from __future__ import annotations

import functools
from collections.abc import Callable
from typing import Any
from uuid import UUID

import pytest

from swiftpy import (
    Application,
    Request,
    Response,
    RouteGroup,
    Router,
    UrlGenerationError,
    action,
    asset,
    helpers,
    json_response,
    redirect,
    secure_asset,
    secure_url,
    to_action,
)
from swiftpy.core import container as container_module
from swiftpy.core.config import ConfigurationError
from swiftpy.core.container import bind_container
from swiftpy.core.container_exceptions import ResolutionError
from swiftpy.core.context import Context
from swiftpy.helpers import helper as helper_module
from swiftpy.helpers import urls as urls_module
from swiftpy.testing.http_client import TestClient


class _UserController:
    async def index(self, request: Request) -> Response:
        return json_response({"users": []})

    async def show(self, request: Request, user_id: int) -> Response:
        return json_response({"user_id": user_id})


class _BoundController:
    def __init__(self, label: str) -> None:
        self.label = label

    async def detail(self, request: Request, item_id: str) -> Response:
        return json_response({"label": self.label, "item_id": item_id})


def _passthrough_decorator(fn: Callable[..., Any]) -> Callable[..., Any]:
    @functools.wraps(fn)
    async def wrapper(*args: Any, **kwargs: Any) -> Any:
        return await fn(*args, **kwargs)

    return wrapper


def test_url_helper_exports_identity() -> None:
    assert UrlGenerationError is urls_module.UrlGenerationError
    assert helper_module.UrlGenerationError is urls_module.UrlGenerationError
    assert action is urls_module.action
    assert asset is urls_module.asset
    assert redirect is urls_module.redirect
    assert secure_asset is urls_module.secure_asset
    assert secure_url is urls_module.secure_url
    assert to_action is urls_module.to_action

    assert helpers.action is urls_module.action
    assert helpers.asset is urls_module.asset
    assert helpers.redirect is urls_module.redirect
    assert helpers.secure_asset is urls_module.secure_asset
    assert helpers.secure_url is urls_module.secure_url
    assert helpers.to_action is urls_module.to_action

    assert helper_module.action is urls_module.action
    assert helper_module.asset is urls_module.asset
    assert helper_module.redirect is urls_module.redirect
    assert helper_module.secure_asset is urls_module.secure_asset
    assert helper_module.secure_url is urls_module.secure_url
    assert helper_module.to_action is urls_module.to_action


def test_asset_and_secure_url_from_config_and_env(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    Application(
        auto_discover_providers=False,
        config={"app": {"url": "http://localhost:8000"}},
    )
    assert asset("img/photo.jpg") == "http://localhost:8000/img/photo.jpg"
    assert asset("/img/photo.jpg") == "http://localhost:8000/img/photo.jpg"
    assert asset("img/photo.jpg?v=2") == "http://localhost:8000/img/photo.jpg?v=2"
    assert secure_asset("img/photo.jpg") == "https://localhost:8000/img/photo.jpg"
    assert secure_url("user/profile") == "https://localhost:8000/user/profile"
    assert secure_url("user/profile", [1]) == "https://localhost:8000/user/profile/1"
    assert (
        secure_url("users", [1, "a b"])
        == "https://localhost:8000/users/1/a%20b"
    )

    # Absolute http(s) URLs respect explicit secure flags (upgrade/downgrade)
    assert asset("https://cdn.example.com/app.js") == "https://cdn.example.com/app.js"
    assert asset("http://cdn.example.com/app.js", secure=True) == "https://cdn.example.com/app.js"
    assert asset("https://cdn.example.com/app.js", secure=False) == "http://cdn.example.com/app.js"
    assert secure_asset("http://cdn.example.com/app.js") == "https://cdn.example.com/app.js"
    assert secure_url("https://cdn.example.com/u") == "https://cdn.example.com/u"
    assert secure_url("http://cdn.example.com/u") == "https://cdn.example.com/u"
    assert secure_url("http://cdn.example.com/u", [42]) == "https://cdn.example.com/u/42"
    assert secure_url("https://cdn.example.com/u", [42]) == "https://cdn.example.com/u/42"
    sample_uuid = UUID("12345678-1234-5678-1234-567812345678")
    assert (
        secure_url("items", [sample_uuid, 3.5])
        == "https://localhost:8000/items/12345678-1234-5678-1234-567812345678/3.5"
    )

    # Non-http schemes and protocol-relative inputs are neutralized as paths
    assert asset("//evil.com/payload.js") == "http://localhost:8000/evil.com/payload.js"
    assert (
        asset("javascript:alert(1)")
        == "http://localhost:8000/javascript:alert(1)"
    )

    # ASSET_URL loaded through config/app.py
    monkeypatch.setenv("ASSET_URL", "http://example.com/assets/")
    Application(auto_discover_providers=False)
    assert asset("img/photo.jpg") == "http://example.com/assets/img/photo.jpg"
    assert secure_asset("img/photo.jpg") == "https://example.com/assets/img/photo.jpg"

    # app.url with path prefix
    Application(
        auto_discover_providers=False,
        config={"app": {"url": "https://api.example.com/v1/"}},
    )
    assert secure_url("user/profile", [7]) == "https://api.example.com/v1/user/profile/7"


def test_url_origin_errors_and_validation() -> None:
    Application(auto_discover_providers=False, config={"app": {}})
    with pytest.raises(ConfigurationError):
        asset("img/photo.jpg")
    with pytest.raises(ConfigurationError):
        secure_url("user/profile")

    Application(
        auto_discover_providers=False,
        config={"app": {"url": "ftp://invalid.example.com"}},
    )
    with pytest.raises(ConfigurationError):
        asset("img/photo.jpg")

    Application(
        auto_discover_providers=False,
        config={"app": {"url": "http://localhost:8000?bad=1"}},
    )
    with pytest.raises(ConfigurationError):
        secure_url("user/profile")

    Application(
        auto_discover_providers=False,
        config={"app": {"url": "http://localhost:8000"}},
    )
    for bad_path in ("a\nb", "a\\b", "a\x00b"):
        with pytest.raises(UrlGenerationError):
            asset(bad_path)
        with pytest.raises(UrlGenerationError):
            secure_url(bad_path)

    bad_segs: tuple[Any, ...] = (True, False, None, "", "a/b", "x\ny")
    for seg in bad_segs:
        with pytest.raises(UrlGenerationError):
            secure_url("user/profile", [seg])

    bad_param_containers: tuple[Any, ...] = ("abc", 123, None)
    for bad_container in bad_param_containers:
        with pytest.raises(TypeError):
            secure_url("user/profile", bad_container)


@pytest.mark.asyncio
async def test_request_scheme_scope_server_and_host_header_injection_protection() -> None:
    # 1. With app.url configured, scheme follows request, Host header is NEVER trusted
    app = Application(
        auto_discover_providers=False,
        config={"app": {"url": "http://trusted.example.com"}},
    )

    @app.get("/check")
    async def check(req: Request) -> Response:
        return json_response(
            {
                "asset": asset("app.js"),
                "action": action(check),
                "secure": secure_url("profile"),
            }
        )

    https_client = TestClient(app, base_url="https://trusted.example.com")
    res = await https_client.get("/check", headers={"Host": "evil.attacker.test"})
    res.assert_ok()
    assert res.json() == {
        "asset": "https://trusted.example.com/app.js",
        "action": "https://trusted.example.com/check",
        "secure": "https://trusted.example.com/profile",
    }

    # 2. Without app.url, falls back to ASGI scope["server"], still ignoring Host header
    app_no_url = Application(auto_discover_providers=False, config={"app": {}})

    @app_no_url.get("/ping")
    async def ping(req: Request) -> Response:
        return json_response(
            {
                "asset": asset("app.js"),
                "secure_asset": secure_asset("app.js"),
                "secure_url": secure_url("user/profile", [1]),
                "action": action(ping),
            }
        )

    client_custom_port = TestClient(app_no_url, base_url="http://internal.local:8080")
    res2 = await client_custom_port.get("/ping", headers={"Host": "evil.com:9999"})
    res2.assert_ok()
    assert res2.json() == {
        "asset": "http://internal.local:8080/app.js",
        "secure_asset": "https://internal.local:8080/app.js",
        "secure_url": "https://internal.local:8080/user/profile/1",
        "action": "http://internal.local:8080/ping",
    }

    # Default port 80 omitted on HTTP and upgraded HTTPS in TestClient
    client_default = TestClient(app_no_url, base_url="http://localhost")
    res3 = await client_default.get("/ping", headers={"Host": "evil.com"})
    res3.assert_ok()
    assert res3.json() == {
        "asset": "http://localhost/app.js",
        "secure_asset": "https://localhost/app.js",
        "secure_url": "https://localhost/user/profile/1",
        "action": "http://localhost/ping",
    }


def test_action_routing_lookup_prefixes_and_errors(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    app = Application(
        auto_discover_providers=False,
        config={"app": {"url": "http://localhost:8000"}},
    )

    api_router = Router()
    api_router.get("/users", _UserController.index)
    app.include_router(api_router, prefix="/api")

    @app.group("/api/v1")
    def v1_routes(group: RouteGroup) -> None:
        group.get("/users/{user_id}", _UserController.show)

    @_passthrough_decorator
    async def decorated_handler(request: Request, slug: str) -> Response:
        return json_response({"slug": slug})

    app.get("/posts/{slug}", decorated_handler)

    async def multi_method(request: Request) -> Response:
        return json_response({"ok": True})

    app.post("/items", multi_method)
    app.get("/items", multi_method)

    async def non_get_only(request: Request) -> Response:
        return json_response({"ok": True})

    app.put("/only-put", non_get_only)
    app.post("/only-put", non_get_only)

    bound_a = _BoundController("A")
    bound_b = _BoundController("B")
    app.get("/bound-a/{item_id}", bound_a.detail)
    app.get("/bound-b/{item_id}", bound_b.detail)

    async def ws_only(websocket: Any) -> None:
        return None

    app.websocket("/ws", ws_only)

    async def unregistered(request: Request) -> Response:
        return json_response({})

    # Controller methods (callable and tuple/list pair), include_router & RouteGroup prefixes
    assert action(_UserController.index) == "http://localhost:8000/api/users"
    assert action((_UserController, "index")) == "http://localhost:8000/api/users"
    assert action([_UserController, "index"]) == "http://localhost:8000/api/users"
    assert (
        action((_UserController, "show"), {"user_id": 1})
        == "http://localhost:8000/api/v1/users/1"
    )
    assert (
        action((_UserController, "show"), {"user_id": 1}, absolute=False)
        == "/api/v1/users/1"
    )
    assert (
        action(
            (_UserController, "show"),
            {"user_id": 1, "tab": "bio", "tags": ["a", "b"], "skip": None},
            absolute=False,
        )
        == "/api/v1/users/1?tab=bio&tags=a&tags=b"
    )

    # Decorated handler, GET precedence, order tie-breaking, bound instances
    assert (
        action(decorated_handler, {"slug": "hello world"}, absolute=False)
        == "/posts/hello%20world"
    )
    assert action(multi_method, absolute=False) == "/items"
    assert action(non_get_only, absolute=False) == "/only-put"
    assert (
        action(bound_b.detail, {"item_id": "xyz"}, absolute=False)
        == "/bound-b/xyz"
    )

    # Errors: websocket route, unregistered, missing/unsafe params, invalid targets
    with pytest.raises(UrlGenerationError):
        action(ws_only)
    with pytest.raises(UrlGenerationError):
        action(unregistered)
    with pytest.raises(UrlGenerationError):
        action((_UserController, "does_not_exist"))
    with pytest.raises(UrlGenerationError):
        action((_UserController, "show"))
    with pytest.raises(UrlGenerationError):
        action((_UserController, "show"), {"user_id": "1/2"})
    with pytest.raises(UrlGenerationError):
        action((_UserController, "show"), {"user_id": True})
    with pytest.raises(UrlGenerationError):
        action((_UserController, "show"), {"user_id": None})

    bad_targets: tuple[Any, ...] = (123, None, _UserController, (_UserController,))
    for bad_target in bad_targets:
        with pytest.raises(TypeError):
            action(bad_target)

    bad_params: tuple[Any, ...] = ([1, 2], "user_id=1")
    for bad_param in bad_params:
        with pytest.raises(TypeError):
            action(_UserController.index, bad_param)

    # Unbootstrapped container error
    monkeypatch.setattr(container_module, "_container_fallback", None)
    token = container_module._container_var.set(None)
    try:
        with pytest.raises(ResolutionError):
            action(_UserController.index)
    finally:
        container_module._container_var.reset(token)


@pytest.mark.asyncio
async def test_redirect_and_to_action_end_to_end() -> None:
    app = Application(
        auto_discover_providers=False,
        config={"app": {"url": "http://localhost:8000"}},
    )

    @app.get("/users/{user}")
    async def show_user(req: Request, user: int) -> Response:
        return json_response({"user": user})

    @app.get("/go-home")
    async def go_home(req: Request) -> Response:
        return redirect("/home")

    @app.get("/go-secure-home")
    async def go_secure_home(req: Request) -> Response:
        return redirect("/home?from=login", status=307, secure=True)

    @app.get("/go-user")
    async def go_user(req: Request) -> Response:
        return to_action(
            show_user,
            {"user": 1},
            302,
            {"X-Framework": "SwiftPY"},
        )

    client = TestClient(app)

    r1 = await client.get("/go-home")
    r1.assert_status(302)
    r1.assert_header("Location", "/home")
    assert r1.body == b""

    r2 = await client.get("/go-secure-home")
    r2.assert_status(307)
    r2.assert_header("Location", "https://localhost:8000/home?from=login")

    r3 = await client.get("/go-user")
    r3.assert_status(302)
    r3.assert_header("Location", "http://localhost:8000/users/1")
    r3.assert_header("X-Framework", "SwiftPY")

    # Absolute redirect passthrough + explicit secure scheme enforcement
    r_abs = redirect("https://swiftpy.dev/docs", status=301)
    assert r_abs.status_code == 301
    assert r_abs.headers["Location"] == "https://swiftpy.dev/docs"
    assert (
        redirect("http://swiftpy.dev/docs", secure=True).headers["Location"]
        == "https://swiftpy.dev/docs"
    )
    assert (
        redirect("https://swiftpy.dev/docs", secure=False).headers["Location"]
        == "http://swiftpy.dev/docs"
    )

    # Security & validation rejections (including leading-space bypasses & malformed hosts)
    for bad_status in (200, 404, 304, True):
        with pytest.raises(ValueError):
            redirect("/home", status=bad_status)

    for bad_target in (
        "",
        "   ",
        "//evil.com",
        " //evil.com",
        " /home",
        "/foo bar",
        "https://@",
        "https://example.com:notaport/ok",
        "javascript:alert(1)",
        " javascript:alert(1)",
        "/home\r\nX-Injected: 1",
        "/home\\evil",
        "/home\x00",
    ):
        with pytest.raises(ValueError):
            redirect(bad_target)

    bad_to: Any = 123
    with pytest.raises(TypeError):
        redirect(bad_to)

    # Confirm Context request was cleared cleanly
    assert Context.get("request") is None


@pytest.mark.asyncio
async def test_multi_app_url_isolation_and_sync_route_redirect_and_multi_params() -> None:
    app_one = Application(
        auto_discover_providers=False,
        config={"app": {"url": "https://one.example.com"}},
    )
    app_two = Application(
        auto_discover_providers=False,
        config={
            "app": {
                "url": "https://two.example.com",
                "asset_url": "https://cdn.two.test/static",
            }
        },
    )

    @app_one.get("/orgs/{org}/members/{member_id}")
    def sync_member(req: Request, org: str, member_id: int) -> Response:
        return redirect("/done")

    @app_two.get("/sync-go")
    def sync_go(req: Request) -> Response:
        return to_action(sync_target, {"id": 9}, status=303)

    @app_two.get("/items/{id}")
    def sync_target(req: Request, id: int) -> Response:
        return Response("ok")

    with bind_container(app_one.container):
        assert (
            action(sync_member, {"org": "acme", "member_id": 5})
            == "https://one.example.com/orgs/acme/members/5"
        )
        assert asset("app.js") == "https://one.example.com/app.js"
        with pytest.raises(UrlGenerationError):
            action(sync_target, {"id": 9})

    with bind_container(app_two.container):
        assert asset("app.js") == "https://cdn.two.test/static/app.js"
        assert action(sync_target, {"id": 9}) == "https://two.example.com/items/9"
        with pytest.raises(UrlGenerationError):
            action(sync_member, {"org": "acme", "member_id": 5})

    client_one = TestClient(app_one)
    res_one = await client_one.get("/orgs/acme/members/5")
    res_one.assert_status(302)
    res_one.assert_header("Location", "/done")

    # Configured https:// app.url is NOT downgraded behind a plain-HTTP proxy request
    client_two = TestClient(app_two)
    res_two = await client_two.get("/sync-go")
    res_two.assert_status(303)
    res_two.assert_header("Location", "https://two.example.com/items/9")

    client_two_https = TestClient(app_two, base_url="https://two.example.com")
    res_two_https = await client_two_https.get("/sync-go")
    res_two_https.assert_status(303)
    res_two_https.assert_header("Location", "https://two.example.com/items/9")

    # Multi-route handler selection by parameters, UUID/float segments, and controller subclass isolation
    class _BaseCtrl:
        async def list_items(self, req: Request) -> Response:
            return Response("base")

    class _ChildCtrl(_BaseCtrl):
        pass

    base_inst = _BaseCtrl()
    child_inst = _ChildCtrl()
    app_multi = Application(
        auto_discover_providers=False,
        config={"app": {"url": "https://multi.example.com"}},
    )

    @app_multi.get("/items")
    @app_multi.get("/orgs/{org}/items")
    async def shared_items(req: Request, org: str = "all") -> Response:
        return Response(org)

    @app_multi.get("/metrics/{uid}/{score}")
    async def show_metric(req: Request, uid: str, score: float) -> Response:
        return Response(f"{uid}:{score}")

    app_multi.get("/child-only", child_inst.list_items)
    app_multi.get("/base-only", base_inst.list_items)

    assert action(shared_items) == "https://multi.example.com/items"
    assert action(shared_items, {"org": "acme"}) == "https://multi.example.com/orgs/acme/items"
    metric_uid = UUID("aaaaaaaa-bbbb-cccc-dddd-eeeeeeeeeeee")
    assert (
        action(show_metric, {"uid": metric_uid, "score": 9.25})
        == "https://multi.example.com/metrics/aaaaaaaa-bbbb-cccc-dddd-eeeeeeeeeeee/9.25"
    )
    with pytest.raises(UrlGenerationError):
        action(show_metric, {"uid": metric_uid, "score": float("nan")})
    assert action((_BaseCtrl, "list_items")) == "https://multi.example.com/base-only"
    assert action((_ChildCtrl, "list_items")) == "https://multi.example.com/child-only"
