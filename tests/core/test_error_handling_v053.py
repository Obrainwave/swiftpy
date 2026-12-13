from __future__ import annotations

import asyncio
import json
import logging
import subprocess
import sys
from pathlib import Path
from typing import TYPE_CHECKING, Any

import pytest

import swiftpy.core.exceptions as exceptions_mod
from swiftpy import (
    Application,
    ExceptionHandler,
    HttpException,
    Limit,
    Lottery,
    RateLimiter,
    ReportableHandler,
    Request,
    Response,
    ShouldntReport,
    areport,
    dd,
    json_response,
    report,
)
from swiftpy.auth.exceptions import AuthenticationError
from swiftpy.console.cli import CLI
from swiftpy.core.container import Container, bind_container
from swiftpy.core.context import Context
from swiftpy.database.exceptions import ModelNotFoundError, RecordNotFoundError
from swiftpy.http.exceptions import (
    BadRequestError,
    ClientDisconnect,
    ForbiddenError,
    InternalServerError,
    MethodNotAllowedError,
    NotFoundError,
    TooManyRequestsError,
    UnauthorizedError,
    ValidationError,
    abort,
)
from swiftpy.http.request import Request as HttpRequest
from swiftpy.testing.http_client import TestClient
from swiftpy.validation.exceptions import ValidationException
from swiftpy.views.engine import View, ViewEngine, view

if TYPE_CHECKING:

    class _OnlyAtTypeCheckTime:
        pass


class _WorkflowError(Exception):
    pass


class _AuditError(Exception):
    pass


class _SubWorkflowError(_WorkflowError):
    pass


class _DomainNotice(Exception):
    pass


class _QuietDomainError(ShouldntReport, Exception):
    pass


class _SlottedNotice(Exception):
    __slots__ = ("code",)

    def __init__(self, code: int) -> None:
        self.code = code
        super().__init__(f"slotted-{code}")


class _TelemetryService:
    def __init__(self) -> None:
        self.events: list[tuple[str, Any]] = []

    async def record(self, name: str, detail: Any) -> None:
        self.events.append((name, detail))


class _UnregisteredService:
    def __init__(self, required_key: str) -> None:
        self.required_key = required_key


class _ContextualError(Exception):
    def __init__(self, job_id: int) -> None:
        self.job_id = job_id
        super().__init__(f"order {job_id} failed")

    def context(self) -> dict[str, Any]:
        return {"job_id": self.job_id, "source": "exception"}


class _AsyncReportRenderError(Exception):
    def __init__(self, code: str, *, also_log: bool = False) -> None:
        self.code = code
        self.also_log = also_log
        super().__init__(code)

    async def context(self) -> dict[str, Any]:
        await asyncio.sleep(0)
        return {"error_code": self.code}

    async def report(self, telemetry: _TelemetryService) -> bool | None:
        await telemetry.record("self_report", self.code)
        return False if self.also_log else None

    async def render(self, request: Request, telemetry: _TelemetryService) -> Response | None:
        await telemetry.record("self_render", request.path)
        if self.code == "fallthrough":
            return None
        return json_response({"code": self.code, "path": request.path}, status_code=418)


def _make_request(
    path: str = "/items",
    headers: list[tuple[bytes, bytes]] | None = None,
) -> Request:
    scope: dict[str, Any] = {
        "type": "http",
        "method": "GET",
        "path": path,
        "headers": headers or [],
    }

    async def dummy_receive() -> dict[str, Any]:
        return {"type": "http.request", "body": b"", "more_body": False}

    return HttpRequest(scope, dummy_receive)


def test_with_exceptions_returns_app_and_abort_uses_typed_subclasses() -> None:
    app = Application(auto_discover_providers=False)
    seen: list[ExceptionHandler] = []

    returned = app.with_exceptions(lambda h: seen.append(h))
    assert returned is app
    assert seen == [app.exception_handler]

    with pytest.raises(BadRequestError):
        abort(400)
    with pytest.raises(UnauthorizedError):
        abort(401)
    with pytest.raises(ForbiddenError):
        abort(403)
    with pytest.raises(NotFoundError):
        abort(404)
    with pytest.raises(MethodNotAllowedError):
        abort(405)
    with pytest.raises(TooManyRequestsError):
        abort(429)
    with pytest.raises(InternalServerError):
        abort(500)
    with pytest.raises(HttpException) as conflict_exc:
        abort(409, "Already exists", headers={"X-Conflict": "1"})
    assert conflict_exc.value.status_code == 409
    assert conflict_exc.value.headers == {"X-Conflict": "1"}


async def test_report_callbacks_stop_return_false_di_and_sync_async_paths(
    caplog: pytest.LogCaptureFixture,
) -> None:
    caplog.set_level(logging.DEBUG, logger="swiftpy.core.exceptions")
    container = Container()
    telemetry = _TelemetryService()
    container.instance(_TelemetryService, telemetry)
    handler = ExceptionHandler(container=container)

    order: list[str] = []

    def first_union(exc: _WorkflowError | _AuditError, svc: _TelemetryService) -> None:
        order.append(f"union:{type(exc).__name__}")
        svc.events.append(("union", str(exc)))

    rep_handle = handler.report(first_union)
    assert isinstance(rep_handle, ReportableHandler)
    assert rep_handle.target_types == (_WorkflowError, _AuditError)

    def explicit_audit(exc: _AuditError) -> bool:
        order.append(f"explicit:{exc}")
        return False

    handler.report(lambda: order.append("zero_arg"))
    handler.report(_AuditError, explicit_audit)

    caplog.clear()
    await handler.report_exception(_AuditError("a1"))
    assert order == ["union:_AuditError", "zero_arg", "explicit:a1"]
    assert not any(r.name == "swiftpy.core.exceptions" for r in caplog.records)

    order.clear()
    caplog.clear()
    await handler.report_exception(_SubWorkflowError("b1"))
    assert order == ["union:_SubWorkflowError", "zero_arg"]
    assert (
        len(
            [
                r
                for r in caplog.records
                if r.getMessage() == "Unhandled exception reported"
                and isinstance(r.exc_info, tuple)
                and str(r.exc_info[1]) == "b1"
            ]
        )
        == 1
    )

    # .stop() halts subsequent callbacks AND default logging
    def stop_cb(_exc: Exception) -> None:
        order.append("stopper")

    handler.report(stop_cb).stop()
    order.clear()
    caplog.clear()
    await handler.report_exception(_WorkflowError("stopped"))
    assert order == ["union:_WorkflowError", "zero_arg", "stopper"]
    assert caplog.records == []


async def test_report_false_without_type_ignore_stops_propagation(
    caplog: pytest.LogCaptureFixture,
) -> None:
    caplog.set_level(logging.INFO, logger="swiftpy.core.exceptions")
    handler = ExceptionHandler()
    seen: list[str] = []

    def handle_err(exc: _WorkflowError) -> bool:
        seen.append(str(exc))
        return False

    def after_cb(_exc: Exception) -> None:
        seen.append("after")

    handler.report(handle_err)
    handler.report(after_cb)

    caplog.clear()
    await handler.report_exception(_WorkflowError("halted"))
    assert seen == ["halted"]
    assert caplog.records == []


async def test_ignore_defaults_shouldnt_report_when_and_stop_ignoring() -> None:
    handler = ExceptionHandler()

    ignored_by_default = [
        NotFoundError(),
        ModelNotFoundError("User", 1),
        RecordNotFoundError("Missing"),
        UnauthorizedError(),
        AuthenticationError("Bad token"),
        ForbiddenError(),
        MethodNotAllowedError(),
        ValidationError(errors={"x": ["bad"]}),
        ValidationException({"x": ["bad"]}),
        TooManyRequestsError(),
        ClientDisconnect(),
        _QuietDomainError("quiet"),
    ]
    for exc in ignored_by_default:
        assert handler.should_report(exc) is False
        assert await handler.ashould_report(exc) is False

    # dd() raises DumpAndDie which inherits HttpException(500) and stays ignored
    with pytest.raises(HttpException) as dd_exc:
        dd("hidden-debug-val")
    assert handler.should_report(dd_exc.value) is False

    # BadRequestError (400) and InternalServerError (500) remain reportable
    assert handler.should_report(BadRequestError("invalid")) is True
    assert handler.should_report(InternalServerError("boom")) is True

    handler.dont_report([_DomainNotice])
    assert handler.should_report(_DomainNotice("ignore")) is False

    async def async_pred(exc: Exception) -> bool:
        await asyncio.sleep(0)
        return "skip-async" in str(exc)

    handler.dont_report_when(lambda exc: "skip-sync" in str(exc))
    handler.dont_report_when(async_pred)

    assert handler.should_report(RuntimeError("skip-sync")) is False
    assert await handler.ashould_report(RuntimeError("skip-async")) is False
    assert await handler.ashould_report(RuntimeError("keep")) is True

    with pytest.raises(TypeError, match="ashould_report"):
        handler.should_report(RuntimeError("needs-async"))

    # stop_ignoring restores HttpException hierarchy and ShouldntReport subclasses
    handler.stop_ignoring(HttpException)
    handler.stop_ignoring(_QuietDomainError)
    assert await handler.ashould_report(NotFoundError()) is True
    assert await handler.ashould_report(UnauthorizedError()) is True
    assert await handler.ashould_report(_QuietDomainError("loud")) is True


async def test_dont_report_duplicates_including_slotted_exceptions(
    caplog: pytest.LogCaptureFixture,
) -> None:
    caplog.set_level(logging.INFO, logger="swiftpy.core.exceptions")
    handler = ExceptionHandler()
    handler.dont_report_duplicates()

    calls: list[str] = []

    def record_call(exc: Exception) -> None:
        calls.append(str(exc))

    handler.report(record_call)

    normal_exc = _WorkflowError("once-only")
    await handler.report_exception(normal_exc)
    await handler.report_exception(normal_exc)
    assert calls == ["once-only"]

    slotted_exc = _SlottedNotice(99)
    await handler.report_exception(slotted_exc)
    await handler.report_exception(slotted_exc)
    await handler.report_exception(_SlottedNotice(99))
    assert calls == ["once-only", "slotted-99", "slotted-99"]


async def test_level_override_and_context_enrichment_with_user_isolation(
    caplog: pytest.LogCaptureFixture,
) -> None:
    caplog.set_level(logging.DEBUG, logger="swiftpy.core.exceptions")
    handler = ExceptionHandler()
    handler.level(_ContextualError, "critical")
    handler.level(_WorkflowError, logging.WARNING)

    handler.context(lambda: {"env": "test", "source": "global", "token": "secret-val"})

    async def async_ctx() -> dict[str, Any]:
        await asyncio.sleep(0)
        return {"trace_id": "abc-123"}

    handler.context(async_ctx)

    req = _make_request("/orders/42")

    class _FakeUser:
        id = 77

    caplog.clear()
    Context.set("auth.user", _FakeUser())
    try:
        await handler.report_exception(_ContextualError(42), request=req)
    finally:
        Context.clear()

    records = [r for r in caplog.records if r.name == "swiftpy.core.exceptions"]
    assert len(records) == 1
    assert records[0].levelno == logging.CRITICAL
    msg = records[0].getMessage()
    assert "job_id" in msg
    assert '"source": "exception"' in msg
    assert '"trace_id": "abc-123"' in msg
    assert '"user_id": 77' in msg
    assert '"token": "[REDACTED]"' in msg
    assert "secret-val" not in msg

    caplog.clear()
    await handler.report_exception(_WorkflowError("warn-me"))
    warn_records = [r for r in caplog.records if r.name == "swiftpy.core.exceptions"]
    assert len(warn_records) == 1
    assert warn_records[0].levelno == logging.WARNING


async def test_throttle_with_lottery_and_limit_fake(
    caplog: pytest.LogCaptureFixture,
) -> None:
    caplog.set_level(logging.ERROR, logger="swiftpy.core.exceptions")
    handler = ExceptionHandler()

    reported: list[str] = []

    def record_reported(exc: Exception) -> None:
        reported.append(str(exc))

    handler.report(record_reported).stop()

    def decide(exc: Exception) -> Lottery | Limit | None:
        if isinstance(exc, _WorkflowError):
            return Lottery.odds(1, 100)
        if isinstance(exc, _AuditError):
            return Limit.per_minute(2).by(f"audit:{exc}")
        return Limit.none()

    handler.throttle(decide)

    with Lottery.always_lose():
        await handler.report_exception(_WorkflowError("drop"))
    assert reported == []

    with Lottery.always_win():
        await handler.report_exception(_WorkflowError("keep"))
    assert reported == ["keep"]

    reported.clear()
    with RateLimiter.fake() as fake:
        await handler.report_exception(_AuditError("k1"))
        await handler.report_exception(_AuditError("k1"))
        await handler.report_exception(_AuditError("k1"))
        await handler.report_exception(_AuditError("k2"))
        assert reported == ["k1", "k1", "k2"]

        fake.advance(60)
        await handler.report_exception(_AuditError("k1"))
        assert reported == ["k1", "k1", "k2", "k1"]


async def test_global_report_and_areport_drain_on_app_shutdown(
    tmp_path: Path,
) -> None:
    app = Application(auto_discover_providers=False, project_root=tmp_path)
    telemetry = _TelemetryService()
    app.container.instance(_TelemetryService, telemetry)
    async_seen: list[str] = []

    async def slow_report(exc: Exception) -> None:
        await asyncio.sleep(0.01)
        async_seen.append(str(exc))

    app.with_exceptions(lambda e: e.report(slow_report))

    async with TestClient(app):
        with bind_container(app.container):
            report("sync-queued-msg")
            report(_AsyncReportRenderError("manual", also_log=False))
            await areport(ValueError("awaited-msg"))

    assert "sync-queued-msg" in async_seen
    assert "manual" in async_seen
    assert "awaited-msg" in async_seen
    assert ("self_report", "manual") in telemetry.events


async def test_render_callbacks_exc_render_di_respond_and_dd_safety(
    tmp_path: Path,
) -> None:
    app = Application(debug=False, auto_discover_providers=False, project_root=tmp_path)
    telemetry = _TelemetryService()
    app.container.instance(_TelemetryService, telemetry)

    def render_workflow(exc: _WorkflowError, request: Request) -> Response | None:
        if exc.args and exc.args[0] == "skip":
            return None
        return json_response({"workflow": str(exc), "path": request.path}, status_code=402)

    def add_handled_header(
        resp: Response, exc: Exception, _req: Request
    ) -> Response:
        resp.headers["X-Handled-Exc"] = type(exc).__name__
        return resp

    def leaked_http(_e: HttpException, _r: Request) -> Response:
        return json_response({"leaked": True}, status_code=499)

    app.with_exceptions(
        lambda h: (
            h.render(render_workflow)
            .render(HttpException, leaked_http)
            .respond(add_handled_header)
        )
    )

    @app.get("/workflow")
    async def workflow_route() -> Response:
        raise _WorkflowError("declined")

    @app.get("/workflow-skip")
    async def workflow_skip_route() -> Response:
        raise _WorkflowError("skip")

    @app.get("/domain-render")
    async def domain_render_route() -> Response:
        raise _AsyncReportRenderError("custom_tea")

    @app.get("/domain-fallthrough")
    async def domain_fallthrough_route() -> Response:
        raise _AsyncReportRenderError("fallthrough")

    @app.get("/dd-guard")
    async def dd_guard_route() -> Response:
        dd("secret-local-var")
        return Response("unreachable")

    async with TestClient(app) as client:
        r1 = await client.get("/workflow")
        assert r1.status_code == 402
        assert r1.json() == {"workflow": "declined", "path": "/workflow"}
        assert r1.headers.get("x-handled-exc") == "_WorkflowError"

        r2 = await client.get("/workflow-skip")
        assert r2.status_code == 500
        assert r2.json() == {"detail": "Internal Server Error"}

        r3 = await client.get("/domain-render")
        assert r3.status_code == 418
        assert r3.json() == {"code": "custom_tea", "path": "/domain-render"}
        assert ("self_render", "/domain-render") in telemetry.events

        r4 = await client.get("/domain-fallthrough")
        assert r4.status_code == 500
        assert r4.json() == {"detail": "Internal Server Error"}

        # DumpAndDie does not match base HttpException renderer or expose secret data
        r5 = await client.get("/dd-guard")
        assert r5.status_code == 500
        assert r5.json() == {"detail": "Internal Server Error"}
        assert "secret-local-var" not in r5.text
        assert "leaked" not in r5.text


async def test_api_first_negotiation_builtin_and_custom_error_pages_and_vendor_publish(
    tmp_path: Path,
) -> None:
    app = Application(debug=False, auto_discover_providers=False, project_root=tmp_path)
    app.with_exceptions(
        lambda h: h.should_render_json_when(
            lambda req, _exc: True if req.is_("api/*") else None
        )
    )

    @app.get("/api/boom")
    async def api_boom() -> Response:
        raise RuntimeError("db credentials leaked")

    @app.get("/web/boom")
    async def web_boom() -> Response:
        raise RuntimeError("db credentials leaked")

    @app.get("/web/teapot")
    async def web_teapot() -> Response:
        raise HttpException(status_code=418, message="Short and stout")

    async with TestClient(app) as client:
        browser_headers = {
            "Accept": "text/html,application/xhtml+xml,application/xml;q=0.9,*/*;q=0.8"
        }

        # Unmatched route returns JSON by default and HTML when browser prefers HTML
        r_missing_json = await client.get("/missing")
        assert r_missing_json.status_code == 404
        assert r_missing_json.json() == {"detail": "Not Found"}

        r_missing_html = await client.get("/missing", headers=browser_headers)
        assert r_missing_html.status_code == 404
        assert "text/html" in r_missing_html.headers.get("content-type", "")
        assert "404" in r_missing_html.text

        # should_render_json_when forces JSON for /api/* even with browser HTML Accept
        r_api_html = await client.get("/api/boom", headers=browser_headers)
        assert r_api_html.status_code == 500
        assert r_api_html.json() == {"detail": "Internal Server Error"}

        # 500 masks internal exception message in built-in HTML error template too
        r_web_500 = await client.get("/web/boom", headers=browser_headers)
        assert r_web_500.status_code == 500
        assert "db credentials leaked" not in r_web_500.text
        assert "Internal Server Error" in r_web_500.text

        # Non-dedicated 418 falls back to built-in 4xx.html template
        r_teapot = await client.get("/web/teapot", headers=browser_headers)
        assert r_teapot.status_code == 418
        assert "418" in r_teapot.text
        assert "Short and stout" in r_teapot.text

        # resources/views/errors overrides built-in; views/errors overrides resources/views/errors
        res_errors = tmp_path / "resources" / "views" / "errors"
        res_errors.mkdir(parents=True)
        (res_errors / "404.html").write_text(
            "<p>Resources 404: {{ title }}</p>", encoding="utf-8"
        )
        r_res_404 = await client.get("/missing", headers=browser_headers)
        assert r_res_404.status_code == 404
        assert "<p>Resources 404: Not Found</p>" in r_res_404.text

        assert CLI().run_for_app(app, ["vendor:publish", "--tag", "swiftpy-errors"]) == 0
        published_404 = tmp_path / "views" / "errors" / "404.html"
        published_5xx = tmp_path / "views" / "errors" / "5xx.html"
        assert published_404.is_file()
        assert published_5xx.is_file()

        published_404.write_text(
            "<h1>Custom Published 404: {{ status_code }}</h1>", encoding="utf-8"
        )
        r_custom_404 = await client.get("/missing", headers=browser_headers)
        assert r_custom_404.status_code == 404
        assert "<h1>Custom Published 404: 404</h1>" in r_custom_404.text


async def test_debug_html_page_renders_diagnostic_details(tmp_path: Path) -> None:
    app = Application(debug=True, auto_discover_providers=False, project_root=tmp_path)

    @app.get("/crash")
    async def crash() -> Response:
        raise ValueError("unexpected state value")

    async with TestClient(app) as client:
        resp = await client.get("/crash", headers={"Accept": "text/html"})
        assert resp.status_code == 500
        assert "text/html" in resp.headers.get("content-type", "")
        assert "ValueError" in resp.text
        assert "unexpected state value" in resp.text


async def test_concurrent_request_context_isolation_in_exception_reporting() -> None:
    handler = ExceptionHandler()
    seen_contexts: list[dict[str, Any]] = []

    async def capture_ctx(exc: Exception) -> bool:
        await asyncio.sleep(0)
        raw = await handler._collect_context_async(exc)
        seen_contexts.append(raw)
        return False

    handler.report(capture_ctx)

    async def worker(uid: int) -> None:
        class _User:
            def __init__(self, user_id: int) -> None:
                self.id = user_id

        req = _make_request(f"/users/{uid}")
        Context.set("request", req)
        Context.set("auth.user", _User(uid))
        try:
            await asyncio.sleep(0)
            await handler.report_exception(_ContextualError(uid), request=req)
        finally:
            Context.clear()

    await asyncio.gather(*(worker(i) for i in range(1, 15)))
    assert len(seen_contexts) == 14
    for ctx in seen_contexts:
        assert ctx["job_id"] == ctx["user_id"]


def test_import_orders_have_no_circular_imports() -> None:
    repo_root = Path(__file__).resolve().parents[2]
    scripts = [
        "import swiftpy.http.exceptions, swiftpy.http.router, swiftpy.core.exceptions, swiftpy.core.application",
        "import swiftpy.core.exceptions, swiftpy.http.router, swiftpy.http.exceptions, swiftpy",
        "import swiftpy.helpers, swiftpy.cache.rate_limiter, swiftpy.support.lottery, swiftpy.core._error_pages",
    ]
    for code in scripts:
        proc = subprocess.run(
            [sys.executable, "-c", code],
            cwd=repo_root,
            capture_output=True,
            text=True,
            check=False,
        )
        assert proc.returncode == 0, f"Import order failed for {code!r}: {proc.stderr}"


async def test_throttle_buckets_unlimited_exact_boundary_none_and_async() -> None:
    handler = ExceptionHandler()
    recorded: list[str] = []

    def track_exc(exc: Exception) -> None:
        recorded.append(f"{type(exc).__name__}:{exc}")

    handler.report(track_exc).stop()

    def first_cb(exc: Exception) -> Limit | None:
        if isinstance(exc, _DomainNotice):
            return Limit.none()
        return None

    async def async_cb(exc: Exception) -> Limit | None:
        await asyncio.sleep(0)
        if isinstance(exc, _WorkflowError):
            if str(exc).startswith("keyed:"):
                return Limit.per_minute(1).by(str(exc))
            return Limit.per_minute(1)
        if isinstance(exc, _AuditError):
            return Limit.per_minute(1)
        return None

    handler.throttle(first_cb).throttle(async_cb)

    with RateLimiter.fake() as fake:
        await handler.report_exception(_WorkflowError("one"))
        await handler.report_exception(_WorkflowError("two"))
        assert recorded == ["_WorkflowError:one"]

        await handler.report_exception(_AuditError("a1"))
        await handler.report_exception(_AuditError("a2"))
        assert recorded == ["_WorkflowError:one", "_AuditError:a1"]

        fake.advance(59)
        await handler.report_exception(_WorkflowError("still-blocked"))
        assert recorded == ["_WorkflowError:one", "_AuditError:a1"]

        fake.advance(1)
        await handler.report_exception(_WorkflowError("after-60s"))
        assert recorded == [
            "_WorkflowError:one",
            "_AuditError:a1",
            "_WorkflowError:after-60s",
        ]

        await handler.report_exception(_WorkflowError("keyed:alpha"))
        await handler.report_exception(_WorkflowError("keyed:alpha"))
        await handler.report_exception(_WorkflowError("keyed:beta"))
        assert recorded[-2:] == [
            "_WorkflowError:keyed:alpha",
            "_WorkflowError:keyed:beta",
        ]

        for idx in range(5):
            await handler.report_exception(_DomainNotice(f"u{idx}"))
            await handler.report_exception(RuntimeError(f"none{idx}"))
        assert "_DomainNotice:u4" in recorded
        assert "RuntimeError:none4" in recorded

        handler.report_sync(_WorkflowError("keyed:sync-async"))
        await handler.aclose()
        assert "_WorkflowError:keyed:sync-async" in recorded


async def test_reporting_and_rendering_callback_order_and_precedence() -> None:
    rep_handler = ExceptionHandler()
    trace: list[str] = []

    def r1(_exc: _WorkflowError) -> None:
        trace.append("r1")

    def r2(_exc: _WorkflowError) -> None:
        trace.append("r2")

    def r3(_exc: _WorkflowError) -> None:
        trace.append("r3")

    rep_handler.report(r1)
    r2_handle = rep_handler.report(r2)
    rep_handler.report(r3)

    await rep_handler.report_exception(_WorkflowError("all"))
    assert trace == ["r1", "r2", "r3"]

    trace.clear()
    r2_handle.stop()
    await rep_handler.report_exception(_WorkflowError("halted"))
    assert trace == ["r1", "r2"]

    app = Application(auto_discover_providers=False)
    render_trace: list[str] = []

    def render_base_skip(exc: _WorkflowError, _req: Request) -> Response | None:
        render_trace.append("base_skip")
        return None

    def render_base_final(exc: _WorkflowError, _req: Request) -> Response:
        render_trace.append("base_final")
        return json_response({"winner": "base_final"}, status_code=400)

    def render_sub_skip(exc: _SubWorkflowError, _req: Request) -> bool:
        render_trace.append("sub_skip")
        return False

    def render_sub_win(exc: _SubWorkflowError, _req: Request) -> Response:
        render_trace.append("sub_win")
        return json_response({"winner": "sub_win"}, status_code=402)

    @app.exception_handler(_SubWorkflowError)
    def fallback_decorator(req: Request, exc: _SubWorkflowError) -> Response:
        render_trace.append("decorator")
        return json_response({"winner": "decorator"}, status_code=409)

    app.with_exceptions(
        lambda h: (
            h.render(render_base_skip)
            .render(render_base_final)
            .render(render_sub_skip)
            .render(render_sub_win)
        )
    )

    resp = await app.exception_handler.handle(
        _SubWorkflowError("sub"), request=_make_request("/orders")
    )
    assert resp.status_code == 402
    assert render_trace == ["sub_skip", "sub_win"]

    render_trace.clear()
    app_fallthrough = Application(auto_discover_providers=False)
    ft_trace: list[str] = []

    def ft_sub(exc: _SubWorkflowError, _req: Request) -> Response | None:
        ft_trace.append("ft_sub")
        return None

    def ft_base(exc: _WorkflowError, _req: Request) -> Response:
        ft_trace.append("ft_base")
        return json_response({"winner": "ft_base"}, status_code=400)

    app_fallthrough.with_exceptions(lambda h: h.render(ft_base).render(ft_sub))
    ft_resp = await app_fallthrough.exception_handler.handle(
        _SubWorkflowError("sub"), request=_make_request("/orders")
    )
    assert ft_resp.status_code == 400
    assert ft_trace == ["ft_sub", "ft_base"]


async def test_failure_resilience_in_callbacks_di_and_logging(
    caplog: pytest.LogCaptureFixture,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    caplog.set_level(logging.INFO, logger="swiftpy.core.exceptions")
    seen_reports: list[str] = []

    def broken_sync_throttle(_exc: Exception) -> Limit | None:
        raise RuntimeError("sync throttle crash")

    async def broken_async_throttle(_exc: Exception) -> Limit | None:
        await asyncio.sleep(0)
        raise RuntimeError("async throttle crash")

    def broken_sync_report(_exc: Exception) -> None:
        raise RuntimeError("sync report crash")

    async def broken_async_report(_exc: Exception) -> None:
        await asyncio.sleep(0)
        raise RuntimeError("async report crash")

    async def broken_di_report(_exc: Exception, _missing: _UnregisteredService) -> None:
        await asyncio.sleep(0)

    def healthy_report(exc: Exception) -> None:
        seen_reports.append(str(exc))

    def render_workflow(_exc: _WorkflowError, _req: Request) -> Response:
        return json_response({"status": "handled"}, status_code=402)

    handler = ExceptionHandler(container=Container())
    handler.throttle(broken_sync_throttle)
    handler.report(broken_sync_report)
    handler.report(broken_async_report)
    handler.report(broken_di_report)
    handler.report(healthy_report)
    handler.render(render_workflow)

    caplog.clear()
    res = await handler.handle(_WorkflowError("resilient"), request=_make_request("/jobs"))
    assert res.status_code == 402
    assert seen_reports == ["resilient"]
    exc_logs = [r.exc_text for r in caplog.records if r.exc_text]
    assert any("sync throttle crash" in t for t in exc_logs)
    assert any("sync report crash" in t for t in exc_logs)
    assert any("async report crash" in t for t in exc_logs)
    assert any("Cannot resolve parameter" in t for t in exc_logs)

    async_throttle_handler = ExceptionHandler()
    async_throttle_seen: list[str] = []

    def record_async_throttle_survived(exc: Exception) -> None:
        async_throttle_seen.append(str(exc))

    async_throttle_handler.throttle(broken_async_throttle)
    async_throttle_handler.report(record_async_throttle_survived).stop()

    caplog.clear()
    await async_throttle_handler.report_exception(_WorkflowError("async-throttle-survived"))
    assert async_throttle_seen == ["async-throttle-survived"]
    assert any(
        "async throttle crash" in r.exc_text
        for r in caplog.records
        if r.exc_text
    )

    bad_render_handler = ExceptionHandler(container=Container())

    async def broken_async_render(_exc: _WorkflowError, _req: Request) -> Response:
        await asyncio.sleep(0)
        raise ValueError("async render crash")

    bad_render_handler.render(broken_async_render)
    res_async_render_fail = await bad_render_handler.handle(
        _WorkflowError("render-fail"), request=_make_request("/jobs")
    )
    assert res_async_render_fail.status_code == 500
    assert json.loads(res_async_render_fail.content) == {"detail": "Internal Server Error"}

    bad_di_render_handler = ExceptionHandler(container=Container())

    async def broken_di_render(
        _exc: _WorkflowError, _req: Request, _missing: _UnregisteredService
    ) -> Response:
        await asyncio.sleep(0)
        return json_response({"ok": True})

    bad_di_render_handler.render(broken_di_render)
    res_di_fail = await bad_di_render_handler.handle(
        _WorkflowError("di-fail"), request=_make_request("/jobs")
    )
    assert res_di_fail.status_code == 500
    assert json.loads(res_di_fail.content) == {"detail": "Internal Server Error"}

    broken_respond_handler = ExceptionHandler()

    def broken_respond(_resp: Response, _exc: Exception, _req: Request) -> Response:
        raise RuntimeError("respond failed")

    broken_respond_handler.respond(broken_respond)
    res_resp_fail = await broken_respond_handler.handle(
        _WorkflowError("resp-fail"), request=_make_request("/jobs")
    )
    assert res_resp_fail.status_code == 500
    assert json.loads(res_resp_fail.content) == {"detail": "Internal Server Error"}

    def broken_logger_log(*_args: Any, **_kwargs: Any) -> None:
        raise OSError("disk full")

    monkeypatch.setattr(exceptions_mod.logger, "log", broken_logger_log)
    res_log_fail = await handler.handle(
        _WorkflowError("log-fail"), request=_make_request("/jobs")
    )
    assert res_log_fail.status_code == 402
    assert json.loads(res_log_fail.content) == {"status": "handled"}
    assert "log-fail" in seen_reports


async def test_api_key_guard_user_context_uses_user_id_not_key_row_id(
    caplog: pytest.LogCaptureFixture,
) -> None:
    handler = ExceptionHandler(debug=False)
    caplog.set_level(logging.ERROR, logger="swiftpy.core.exceptions")

    caplog.clear()
    Context.clear()
    try:
        Context.set("__swiftpy_auth_guard__", "api_key")
        Context.set("__swiftpy_current_user__", {"id": 999, "user_id": 42})
        await handler.report_exception(
            _WorkflowError("api-key-user"), request=_make_request("/keys")
        )
    finally:
        Context.clear()

    assert len(caplog.records) == 1
    assert '"user_id": 42' in caplog.records[0].getMessage()
    assert '"user_id": 999' not in caplog.records[0].getMessage()

    caplog.clear()
    Context.clear()
    try:
        Context.set("__swiftpy_auth_guard__", "jwt")
        Context.set("__swiftpy_current_user__", {"id": 77, "user_id": 42})
        await handler.report_exception(
            _WorkflowError("jwt-user"), request=_make_request("/jwt")
        )
    finally:
        Context.clear()

    assert len(caplog.records) == 1
    assert '"user_id": 77' in caplog.records[0].getMessage()


async def test_render_and_respond_unified_di_binding_in_any_order() -> None:
    container = Container()
    telemetry = _TelemetryService()
    container.instance(_TelemetryService, telemetry)
    handler = ExceptionHandler(debug=False, container=container)

    async def render_exc_then_di(
        exc: _WorkflowError, svc: _TelemetryService
    ) -> Response:
        await svc.record("render_exc_then_di", str(exc))
        return json_response({"rendered": str(exc)}, status_code=402)

    def render_di_then_exc(svc: _TelemetryService, exc: _AuditError) -> Response:
        svc.events.append(("render_di_then_exc", str(exc)))
        return json_response({"audit": str(exc)}, status_code=409)

    def respond_with_request_only(resp: Response, req: Request) -> Response:
        resp.headers["X-Seen-Path"] = req.path
        return resp

    def respond_with_di(resp: Response, svc: _TelemetryService) -> Response:
        svc.events.append(("respond_di", resp.status_code))
        resp.headers["X-DI-Count"] = str(len(svc.events))
        return resp

    handler.render(render_exc_then_di)
    handler.render(render_di_then_exc)
    handler.respond(respond_with_request_only)
    handler.respond(respond_with_di)

    res_workflow = await handler.handle(
        _WorkflowError("step-failed"), request=_make_request("/dispatch")
    )
    assert res_workflow.status_code == 402
    assert res_workflow.headers["X-Seen-Path"] == "/dispatch"
    assert ("render_exc_then_di", "step-failed") in telemetry.events
    assert ("respond_di", 402) in telemetry.events

    res_audit = await handler.handle(
        _AuditError("tamper"), request=_make_request("/audit")
    )
    assert res_audit.status_code == 409
    assert res_audit.headers["X-Seen-Path"] == "/audit"
    assert ("render_di_then_exc", "tamper") in telemetry.events
    assert ("respond_di", 409) in telemetry.events


async def test_manual_report_and_areport_forward_active_request(
    caplog: pytest.LogCaptureFixture,
) -> None:
    container = Container()
    handler = ExceptionHandler(debug=False, container=container)
    container.instance(ExceptionHandler, handler)

    observed_paths: list[tuple[str, str]] = []

    def on_workflow(exc: _WorkflowError, req: Request) -> None:
        observed_paths.append((str(exc), req.path))

    handler.report(on_workflow)
    caplog.set_level(logging.INFO, logger="swiftpy.core.exceptions")

    req = _make_request("/orders/99")
    Context.clear()
    try:
        Context.set("request", req)
        with bind_container(container):
            report(_WorkflowError("sync-with-req"))
            await areport(_WorkflowError("async-with-req"))
            await areport(BadRequestError("bad-order"))
        await handler.aclose()
    finally:
        Context.clear()

    assert observed_paths == [
        ("sync-with-req", "/orders/99"),
        ("async-with-req", "/orders/99"),
    ]
    log_text = "\n".join(r.getMessage() for r in caplog.records)
    assert "HTTP 400 GET /orders/99: bad-order" in log_text


async def test_type_checking_sibling_union_and_closure_annotations_resolve() -> None:
    handler = ExceptionHandler(debug=False)
    union_seen: list[str] = []
    closure_seen: list[str] = []

    class _LocalFailure(Exception):
        pass

    def on_union(
        exc: _WorkflowError | _AuditError,
        _ghost: _OnlyAtTypeCheckTime | None = None,
    ) -> bool:
        union_seen.append(str(exc))
        return False

    def on_local(exc: _LocalFailure) -> bool:
        closure_seen.append(str(exc))
        return False

    handler.report(on_union)
    handler.report(on_local)

    await handler.report_exception(_WorkflowError("u1"))
    await handler.report_exception(_AuditError("u2"))
    await handler.report_exception(ValueError("unrelated"))
    await handler.report_exception(_LocalFailure("loc1"))

    assert union_seen == ["u1", "u2"]
    assert closure_seen == ["loc1"]


def test_dont_report_prunes_prior_stop_ignoring_subclasses() -> None:
    handler = ExceptionHandler(debug=False)
    handler.stop_ignoring(_SubWorkflowError)
    assert handler.should_report(_SubWorkflowError("first")) is True

    handler.dont_report(_WorkflowError)
    assert handler.should_report(_WorkflowError("parent")) is False
    assert handler.should_report(_SubWorkflowError("child")) is False


async def test_html_error_page_precedence_and_content_type_preservation(
    tmp_path: Path,
) -> None:
    errors_dir = tmp_path / "views" / "errors"
    errors_dir.mkdir(parents=True)
    (errors_dir / "500.html").write_text(
        "<h1>Custom 500 {{ exception.message }}</h1>",
        encoding="utf-8",
    )
    (errors_dir / "4xx.html").write_text(
        "<h1>Custom 4xx {{ status_code }}</h1>",
        encoding="utf-8",
    )

    browser_headers = [(b"accept", b"text/html,application/xhtml+xml,*/*;q=0.8")]

    debug_app = Application(
        debug=True, auto_discover_providers=False, project_root=tmp_path
    )
    debug_500 = await debug_app.exception_handler.handle(
        RuntimeError("boom-secret-trace"),
        request=_make_request("/boom", headers=browser_headers),
    )
    assert debug_500.status_code == 500
    assert debug_500.headers["content-type"].startswith("text/html")
    debug_body = debug_500.content.decode("utf-8")
    assert "boom-secret-trace" in debug_body
    assert "Custom 500" not in debug_body

    prod_app = Application(
        debug=False, auto_discover_providers=False, project_root=tmp_path
    )
    prod_500 = await prod_app.exception_handler.handle(
        RuntimeError("secret-db-password"),
        request=_make_request("/boom", headers=browser_headers),
    )
    assert prod_500.status_code == 500
    assert "Custom 500 Internal Server Error" in prod_500.content.decode("utf-8")

    prod_404 = await prod_app.exception_handler.handle(
        NotFoundError("Gone"),
        request=_make_request("/missing", headers=browser_headers),
    )
    assert prod_404.status_code == 404
    assert "Custom 4xx 404" in prod_404.content.decode("utf-8")

    spoofed_ct = await prod_app.exception_handler.handle(
        HttpException(
            message="Missing",
            status_code=404,
            headers={"Content-Type": "application/json", "X-Custom-Error": "yes"},
        ),
        request=_make_request("/spoof", headers=browser_headers),
    )
    assert spoofed_ct.status_code == 404
    assert spoofed_ct.headers["content-type"] == "text/html; charset=utf-8"
    assert spoofed_ct.headers["X-Custom-Error"] == "yes"


def test_sync_throttle_exception_fails_open_like_async() -> None:
    handler = ExceptionHandler(debug=False)
    seen: list[str] = []
    second_calls: list[str] = []

    def broken_throttle(_exc: Exception) -> Limit:
        raise RuntimeError("throttle store broken")

    def deny_throttle(exc: Exception) -> Lottery:
        second_calls.append(str(exc))
        return Lottery.odds(0, 1)

    def record_workflow(exc: _WorkflowError) -> bool:
        seen.append(str(exc))
        return False

    handler.throttle(broken_throttle)
    handler.throttle(deny_throttle)
    handler.report(_WorkflowError, record_workflow)

    handler.report_sync(_WorkflowError("fail-open"))
    assert seen == ["fail-open"]
    assert second_calls == []


async def test_render_dict_and_respond_view_preserve_error_status_codes(
    tmp_path: Path,
) -> None:
    views_dir = tmp_path / "views"
    views_dir.mkdir(parents=True)
    (views_dir / "custom_err.html").write_text(
        "<p>Status={{ code }}</p>", encoding="utf-8"
    )
    engine = ViewEngine(paths=[views_dir])

    def render_not_found(exc: NotFoundError) -> dict[str, str]:
        return {"missing": exc.message}

    def render_workflow(exc: _WorkflowError) -> dict[str, str]:
        return {"err": str(exc)}

    handler = ExceptionHandler(debug=False)
    handler.render(NotFoundError, render_not_found)
    handler.render(_WorkflowError, render_workflow)

    res_404 = await handler.handle(
        NotFoundError("no-item"), request=_make_request("/items/1")
    )
    assert res_404.status_code == 404
    assert json.loads(res_404.content) == {"missing": "no-item"}

    res_500 = await handler.handle(
        _WorkflowError("worker-down"), request=_make_request("/jobs")
    )
    assert res_500.status_code == 500
    assert json.loads(res_500.content) == {"err": "worker-down"}

    def respond_default_view(resp: Response, _exc: Exception) -> View:
        return view("custom_err", {"code": resp.status_code}, engine=engine)

    view_handler = ExceptionHandler(debug=False)
    view_handler.respond(respond_default_view)
    res_view = await view_handler.handle(
        NotFoundError("missing"), request=_make_request("/page")
    )
    assert res_view.status_code == 404
    assert "Status=404" in res_view.content.decode("utf-8")

    def respond_explicit_status_view(resp: Response, _exc: Exception) -> View:
        return view(
            "custom_err",
            {"code": resp.status_code},
            status_code=418,
            engine=engine,
        )

    explicit_status_handler = ExceptionHandler(debug=False)
    explicit_status_handler.respond(respond_explicit_status_view)
    res_418 = await explicit_status_handler.handle(
        NotFoundError("teapot"), request=_make_request("/tea")
    )
    assert res_418.status_code == 418


async def test_report_from_worker_thread_and_background_task_cap(
    caplog: pytest.LogCaptureFixture,
) -> None:
    app = Application(debug=False)
    recorded: list[str] = []

    async def async_record(exc: _WorkflowError) -> bool:
        await asyncio.sleep(0)
        recorded.append(str(exc))
        return False

    app.with_exceptions(lambda e: e.report(async_record))
    await app.startup()
    try:
        with bind_container(app.container):
            await asyncio.to_thread(report, _WorkflowError("from-worker-thread"))
    finally:
        await app.shutdown()

    assert recorded == ["from-worker-thread"]

    gate = asyncio.Event()
    bounded_handler = ExceptionHandler(debug=False)

    async def slow_reporter(_exc: _WorkflowError) -> bool:
        await gate.wait()
        return False

    bounded_handler.report(slow_reporter)
    caplog.set_level(logging.WARNING, logger="swiftpy.core.exceptions")

    total = exceptions_mod._MAX_BACKGROUND_REPORT_TASKS + 5
    for idx in range(total):
        bounded_handler.report_sync(_WorkflowError(f"bg-{idx}"))

    assert (
        len(bounded_handler._background_tasks)
        <= exceptions_mod._MAX_BACKGROUND_REPORT_TASKS
    )
    assert any("cap" in r.getMessage() for r in caplog.records)

    gate.set()
    await bounded_handler.aclose()
    assert len(bounded_handler._background_tasks) == 0
