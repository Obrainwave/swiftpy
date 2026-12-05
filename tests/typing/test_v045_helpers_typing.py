from __future__ import annotations

import base64
from abc import ABC, abstractmethod
from datetime import datetime
from pathlib import Path
from types import SimpleNamespace
from typing import Any, NoReturn, assert_type

import pytest

from swiftpy import (
    Application,
    Container,
    DecryptException,
    DumpAndDie,
    Request,
    Response,
    UrlGenerationError,
    abort_if,
    abort_unless,
    action,
    app,
    app_path,
    asset,
    atap,
    base_path,
    blank,
    config_path,
    database_path,
    dd,
    decrypt,
    dump,
    encrypt,
    filled,
    json_response,
    literal,
    now,
    once,
    redirect,
    request,
    resolve,
    retry,
    secure_asset,
    secure_url,
    storage_path,
    tap,
    throw_if,
    throw_unless,
    to_action,
    today,
)
from swiftpy.core.context import Context
from swiftpy.helpers import helper as helper_module
from swiftpy.support import crypt as crypt_module
from swiftpy.support import dates as dates_module
from swiftpy.support import debug as debug_module
from swiftpy.support import flow as flow_module
from swiftpy.support import values as values_module


class _TypedService:
    def greet(self) -> str:
        return "hello"


class _TypedInterface(ABC):
    @abstractmethod
    def run(self) -> int: ...


class _TypedModel:
    def __init__(self, name: str) -> None:
        self.name = name

    def update(self, *, name: str) -> int:
        self.name = name
        return 1

    async def save(self) -> int:
        return 1

    @once
    def cached_name(self) -> str:
        return self.name


@once
def _cached_token() -> str:
    return "tok"


def _halt_via_dd() -> NoReturn:
    dd("debug")


async def _verify_v045_helpers_static_types() -> None:
    """Static type-checker contract for v0.4.5 path, URL, flow, value, date, debug, and crypt helpers."""
    assert_type(base_path(), Path)
    assert_type(base_path("routes/api.py"), Path)
    assert_type(app_path("http/controllers"), Path)
    assert_type(config_path("app.py"), Path)
    assert_type(database_path("seeders"), Path)
    assert_type(storage_path("logs/swiftpy.log"), Path)

    assert_type(asset("img/photo.jpg"), str)
    assert_type(secure_asset("img/photo.jpg"), str)
    assert_type(secure_url("user/profile", [1]), str)
    assert_type(action(_cached_token), str)
    assert_type(action((_TypedModel, "cached_name"), {"id": 1}, absolute=False), str)
    assert_type(redirect("/home", status=302), Response)
    assert_type(to_action(_cached_token, {"id": 1}, 302, {"X-Test": "1"}), Response)

    abort_if(False, 403, "Denied", headers={"X-A": "1"})
    abort_unless(True, 403)

    assert_type(throw_if(False, ValueError, "bad"), bool)
    assert_type(throw_unless("ok", RuntimeError), str)
    maybe_text: str | None = "present"
    assert_type(throw_unless(maybe_text, RuntimeError), str)

    async def async_zero() -> str:
        return "async0"

    async def async_attempt(attempt: int) -> int:
        return attempt

    def sync_zero() -> str:
        return "sync0"

    def sync_attempt(attempt: int) -> int:
        return attempt

    assert_type(await retry(2, async_zero), str)
    assert_type(await retry(2, async_attempt), int)
    assert_type(await retry(2, sync_zero), str)
    assert_type(await retry([0.0], sync_attempt, when=lambda _e: False), int)
    assert_type(_cached_token(), str)

    assert_type(blank(""), bool)
    assert_type(filled("ok"), bool)
    assert_type(literal(name="Joe", count=1), SimpleNamespace)

    model = _TypedModel("Ada")
    assert_type(tap(model, lambda m: m.update(name="Grace")), _TypedModel)
    assert_type(tap(model).update(name="Lin"), _TypedModel)

    async def async_tap_cb(m: _TypedModel) -> int:
        return await m.save()

    assert_type(await atap(model, async_tap_cb), _TypedModel)
    assert_type(await atap(model).save(), _TypedModel)
    assert_type(model.cached_name(), str)

    assert_type(now(), datetime)
    assert_type(today("UTC"), datetime)

    assert_type(app(), Container)
    assert_type(app(_TypedService), _TypedService)
    assert_type(resolve(_TypedService), _TypedService)
    _iface_app: _TypedInterface = app(_TypedInterface)
    _iface_res: _TypedInterface = resolve(_TypedInterface)
    _ = (_iface_app, _iface_res)

    if False:
        assert_type(request(), Request)
        assert_type(request(None), Request)
        assert_type(request("page", "1"), Any)
        _halt_via_dd()

    dump({"ok": True})
    token = assert_type(encrypt({"ok": True}), str)
    assert_type(decrypt(token), Any)
    assert_type(decrypt(token, serialize=False), str)


@pytest.mark.asyncio
async def test_v045_helpers_typing_runtime_smoke() -> None:
    assert DecryptException is crypt_module.DecryptException
    assert DumpAndDie is debug_module.DumpAndDie
    assert UrlGenerationError is helper_module.UrlGenerationError
    assert now is dates_module.now
    assert once is flow_module.once
    assert blank is values_module.blank

    key = "base64:" + base64.b64encode(b"K" * 32).decode("ascii")
    application = Application(
        auto_discover_providers=False,
        config={"app": {"url": "http://localhost:8000", "key": key, "cipher": "AES-256-GCM"}},
    )

    @application.get("/typing-action")
    async def typing_route(req: Request) -> Response:
        return json_response({"ok": True, "url": action(typing_route)})

    Context.clear()
    try:
        assert base_path().is_absolute()
        assert asset("app.js") == "http://localhost:8000/app.js"
        assert action(typing_route) == "http://localhost:8000/typing-action"
        assert redirect("/home").status_code == 302
        assert to_action(typing_route).headers["Location"] == "http://localhost:8000/typing-action"
        assert blank("") is True
        assert filled("x") is True
        assert literal(a=1).a == 1
        assert await retry(2, lambda: "ok") == "ok"
        assert _cached_token() == "tok"
        assert now().tzinfo is not None
        assert today().hour == 0
        assert isinstance(app(_TypedService), _TypedService)
        tok = encrypt({"k": 1})
        assert decrypt(tok) == {"k": 1}
    finally:
        Context.clear()
