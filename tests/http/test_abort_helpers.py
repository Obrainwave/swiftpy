from __future__ import annotations

from types import MappingProxyType
from typing import Any

import pytest

from swiftpy import (
    Application,
    HttpException,
    Request,
    Response,
    abort_if,
    abort_unless,
    helpers,
    json_response,
)
from swiftpy.core import exceptions as core_exceptions
from swiftpy.helpers import helper as helper_module
from swiftpy.http import exceptions as http_exceptions
from swiftpy.testing.http_client import TestClient


def test_abort_helper_exports_identity() -> None:
    assert abort_if is http_exceptions.abort_if
    assert abort_unless is http_exceptions.abort_unless
    assert core_exceptions.abort_if is http_exceptions.abort_if
    assert core_exceptions.abort_unless is http_exceptions.abort_unless
    assert helpers.abort_if is http_exceptions.abort_if
    assert helpers.abort_unless is http_exceptions.abort_unless
    assert helper_module.abort_if is http_exceptions.abort_if
    assert helper_module.abort_unless is http_exceptions.abort_unless


def test_abort_if_and_unless_truthiness_and_validation() -> None:
    # Falsy values pass through for abort_if
    falsy_values: tuple[Any, ...] = (False, 0, "", None, [], {})
    for falsy in falsy_values:
        abort_if(falsy, 403)

    # Truthy values pass through for abort_unless
    truthy_values: tuple[Any, ...] = (True, 1, "ok", [1], {"a": 1})
    for truthy in truthy_values:
        abort_unless(truthy, 403)

    # Truthy values abort for abort_if
    for truthy in (True, 1, "yes", [0]):
        with pytest.raises(HttpException) as exc_info:
            abort_if(truthy, 403)
        assert exc_info.value.status_code == 403
        assert exc_info.value.message == "Forbidden"

    # Falsy values abort for abort_unless
    for falsy in falsy_values:
        with pytest.raises(HttpException) as exc_info:
            abort_unless(falsy, 401, "Missing auth", headers={"WWW-Authenticate": "Bearer"})
        assert exc_info.value.status_code == 401
        assert exc_info.value.message == "Missing auth"
        assert exc_info.value.headers == {"WWW-Authenticate": "Bearer"}

    # Invalid status codes rejected when triggered
    bad_codes: tuple[Any, ...] = (99, 600, True, "403")
    for bad_code in bad_codes:
        with pytest.raises(ValueError):
            abort_if(True, bad_code)
        with pytest.raises(ValueError):
            abort_unless(False, bad_code)

    # Mapping headers accepted; CRLF injection in headers rejected
    with pytest.raises(HttpException) as map_exc:
        abort_if(True, 403, "Forbidden", headers=MappingProxyType({"X-Mapping": "ok"}))
    assert map_exc.value.headers == {"X-Mapping": "ok"}

    with pytest.raises(ValueError, match="CR, LF, or NUL"):
        abort_if(True, 403, "Forbidden", headers={"X-Bad": "a\r\nInjected: 1"})


@pytest.mark.asyncio
async def test_abort_if_and_unless_through_test_client() -> None:
    app = Application(auto_discover_providers=False)

    @app.get("/admin-only")
    async def admin_only(request: Request) -> Response:
        is_admin = request.get("admin") == "1"
        abort_unless(
            is_admin,
            403,
            "Admins only",
            headers={"X-Policy": "rbac"},
        )
        return json_response({"ok": True})

    @app.get("/maintenance")
    async def maintenance(request: Request) -> Response:
        in_maint = request.get("down") == "1"
        abort_if(
            in_maint,
            503,
            "Scheduled maintenance",
            headers={"Retry-After": "120"},
        )
        return json_response({"healthy": True})

    client = TestClient(app)

    r_denied = await client.get("/admin-only")
    r_denied.assert_status(403)
    r_denied.assert_header("X-Policy", "rbac")
    r_denied.assert_json({"detail": "Admins only"})

    r_ok = await client.get("/admin-only?admin=1")
    r_ok.assert_ok()
    r_ok.assert_json({"ok": True})

    r_maint = await client.get("/maintenance?down=1")
    r_maint.assert_status(503)
    r_maint.assert_header("Retry-After", "120")

    r_up = await client.get("/maintenance")
    r_up.assert_ok()
    r_up.assert_json({"healthy": True})
