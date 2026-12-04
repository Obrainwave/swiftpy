from __future__ import annotations

from typing import Any

import pytest

from swiftpy import (
    Application,
    DumpAndDie,
    HttpException,
    Model,
    Request,
    Response,
    dd,
    dump,
    helpers,
    json_response,
    support,
)
from swiftpy.core import container as container_module
from swiftpy.helpers import helper as helper_module
from swiftpy.support import debug as debug_module
from swiftpy.testing.http_client import TestClient


def test_debug_helper_exports_identity() -> None:
    assert DumpAndDie is debug_module.DumpAndDie
    assert dd is debug_module.dd
    assert dump is debug_module.dump
    assert support.DumpAndDie is debug_module.DumpAndDie
    assert support.dd is debug_module.dd
    assert support.dump is debug_module.dump
    assert helpers.DumpAndDie is debug_module.DumpAndDie
    assert helpers.dd is debug_module.dd
    assert helpers.dump is debug_module.dump
    assert helper_module.DumpAndDie is debug_module.DumpAndDie
    assert helper_module.dd is debug_module.dd
    assert helper_module.dump is debug_module.dump


def test_dump_formatting_cycles_truncation_and_production_silencing(
    capsys: pytest.CaptureFixture[str],
) -> None:
    Application(auto_discover_providers=False, config={"app": {"env": "local", "debug": False}})

    # Empty dump is a no-op
    dump()
    assert capsys.readouterr().err == ""

    # Preserves insertion order and handles multiple values
    dump({"z": 1, "a": 2}, [10, 20])
    err = capsys.readouterr().err
    assert "'z': 1, 'a': 2" in err
    assert "[10, 20]" in err

    # Self-referential / cyclic structures do not recurse infinitely
    cyclic: list[Any] = []
    cyclic.append(cyclic)
    dump(cyclic)
    assert "Recursion on list" in capsys.readouterr().err

    # Oversized values are truncated cleanly at 64 KiB
    huge = "x" * 100_000
    dump(huge)
    truncated_err = capsys.readouterr().err
    assert "... [truncated]" in truncated_err
    assert len(truncated_err) < 70_000

    # Multi-argument truncation and exact truncation boundary + Unicode + custom __repr__
    exact_65536_raw = "u" * 65_534  # pformat quotes add 2 chars -> 65,536 chars (not truncated)
    dump(exact_65536_raw)
    assert "... [truncated]" not in capsys.readouterr().err

    dump("a" * 70_000, "b" * 70_000, "Unicode-✓-🚀")
    multi_err = capsys.readouterr().err
    assert multi_err.count("... [truncated]") == 2
    assert "Unicode-✓-🚀" in multi_err

    class _CustomRepr:
        def __repr__(self) -> str:
            return "<CustomRepr ok=True>"

    class _BrokenRepr:
        def __repr__(self) -> str:
            raise RuntimeError("repr exploded")

    dump(_CustomRepr())
    marker = "continued"
    assert marker == "continued"
    assert "<CustomRepr ok=True>" in capsys.readouterr().err

    with pytest.raises(RuntimeError, match="repr exploded"):
        dump(_BrokenRepr())

    # Wide container truncates cleanly through the bounded stream without formatting everything
    dump(list(range(200_000)))
    wide_err = capsys.readouterr().err
    assert "... [truncated]" in wide_err
    assert len(wide_err) < 70_000

    # Config instances and ORM __hidden__ fields are redacted in dump()
    class _SecretUser(Model):
        __table__ = "users"
        __guarded__ = []
        __hidden__ = ["password"]
        id: int
        email: str
        password: str

    app_local = Application(
        auto_discover_providers=False,
        config={"app": {"env": "local", "debug": True, "key": "super-secret-app-key"}},
    )
    user = _SecretUser(id=1, email="ada@example.com", password="plaintext-password-123")
    dump(app_local.config, user)
    redacted_err = capsys.readouterr().err
    assert "<Config [redacted]>" in redacted_err
    assert "super-secret-app-key" not in redacted_err
    assert "ada@example.com" in redacted_err
    assert "plaintext-password-123" not in redacted_err
    assert "[REDACTED]" in redacted_err

    # Production/staging with debug=False (including string "false") silences dump and dd output
    for env_name in ("production", "prod", "staging"):
        app_silenced = Application(
            auto_discover_providers=False,
            config={"app": {"env": env_name, "debug": False}},
        )
        dump("sensitive-secret")
        assert capsys.readouterr().err == ""
        with pytest.raises(DumpAndDie):
            dd("sensitive-secret")
        assert capsys.readouterr().err == ""

        # String "false" in config must also keep production/staging silenced
        app_silenced.config.set("app.debug", "false")
        dump("sensitive-string-false")
        assert capsys.readouterr().err == ""


def test_dd_raises_dump_and_die_without_exiting_process(
    capsys: pytest.CaptureFixture[str],
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    Application(auto_discover_providers=False, config={"app": {"env": "local", "debug": True}})

    reached_after_dd = False
    with pytest.raises(DumpAndDie) as exc_info:
        dd({"key": "value"}, 42)
        reached_after_dd = True  # pragma: no cover
    assert not reached_after_dd
    assert isinstance(exc_info.value, HttpException)
    assert exc_info.value.status_code == 500
    captured = capsys.readouterr().err
    assert "'key': 'value'" in captured
    assert "42" in captured

    # Behavior when container is unbootstrapped (must not leak previous Config._instance)
    Application(
        auto_discover_providers=False,
        config={"app": {"env": "production", "debug": False}},
    )
    monkeypatch.setattr(container_module, "_container_fallback", None)
    token = container_module._container_var.set(None)
    try:
        dump("unbootstrapped-dump")
        assert "unbootstrapped-dump" in capsys.readouterr().err
        with pytest.raises(DumpAndDie):
            dd("unbootstrapped-dd")
        assert "unbootstrapped-dd" in capsys.readouterr().err
    finally:
        container_module._container_var.reset(token)


@pytest.mark.asyncio
async def test_dd_inside_http_requests_never_leaks_dumped_values(
    capsys: pytest.CaptureFixture[str],
) -> None:
    for debug_flag, expected_detail in (
        (False, "Internal Server Error"),
        (True, "Execution halted by dd()."),
    ):
        app = Application(
            auto_discover_providers=False,
            debug=debug_flag,
            config={"app": {"env": "local", "debug": debug_flag}},
        )

        @app.get("/inspect")
        async def inspect_route(req: Request) -> Response:
            dd({"secret_token": "super-secret-leak"})
            return json_response({"unreachable": True})

        client = TestClient(app)
        res = await client.get("/inspect")
        res.assert_status(500)
        res.assert_json({"detail": expected_detail})
        assert "super-secret-leak" not in res.text
        assert "super-secret-leak" in capsys.readouterr().err

    # Custom generic HttpException handler must NOT leak DumpAndDie message when debug=False
    app_custom = Application(
        auto_discover_providers=False,
        debug=False,
        config={"app": {"env": "production", "debug": False}},
    )

    @app_custom.exception_handler(HttpException)
    async def custom_http_handler(req: Request, exc: HttpException) -> Response:
        return json_response({"custom_detail": exc.message}, status_code=exc.status_code)

    @app_custom.get("/dd-prod")
    async def dd_prod(req: Request) -> Response:
        dd("top-secret")
        return json_response({"ok": True})

    res_prod = await TestClient(app_custom).get("/dd-prod")
    res_prod.assert_status(500)
    res_prod.assert_json({"detail": "Internal Server Error"})
    assert "Execution halted" not in res_prod.text
    assert "top-secret" not in res_prod.text
    assert capsys.readouterr().err == ""
