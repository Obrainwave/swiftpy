from __future__ import annotations

import logging
from typing import Any, assert_type

from swiftpy import (
    Application,
    ExceptionHandler,
    HttpException,
    Limit,
    Lottery,
    LotteryFake,
    ReportableHandler,
    Request,
    Response,
    ShouldntReport,
    Unlimited,
    areport,
    json_response,
    report,
)


class _SampleDomainError(ShouldntReport, Exception):
    pass


class _CustomLottery(Lottery):
    pass


async def _verify_v053_error_handling_static_types(
    app: Application,
    request: Request,
    response: Response,
) -> None:
    assert_type(request.is_("admin/*", "api/v*"), bool)
    assert_type(request.is_json(), bool)
    assert_type(request.ajax(), bool)
    assert_type(request.wants_json(), bool)
    assert_type(request.accepts_any_content_type(), bool)
    assert_type(request.expects_json(), bool)
    assert_type(request.prefers_html(), bool)

    lim_sec = assert_type(Limit.per_second(5), Limit)
    lim_min = assert_type(Limit.per_minute(60), Limit)
    lim_mins = assert_type(Limit.per_minutes(5, 100), Limit)
    lim_hr = assert_type(Limit.per_hour(1000), Limit)
    lim_hrs = assert_type(Limit.per_hours(2, 500), Limit)
    lim_day = assert_type(Limit.per_day(5000), Limit)
    lim_days = assert_type(Limit.per_days(7, 10000), Limit)
    lim_by = assert_type(lim_min.by("user:1"), Limit)
    lim_none = assert_type(Limit.none(), Unlimited)
    assert_type(lim_none.by("u"), Unlimited)
    assert_type(Unlimited.per_minute(10), Limit)
    assert_type(lim_sec.is_unlimited, bool)
    assert_type(lim_sec.decay_seconds, float)
    assert_type(lim_sec.max_attempts, int)
    assert_type(lim_sec.key, str)

    lot = assert_type(Lottery.odds(1, 100), Lottery)
    custom_lot = assert_type(_CustomLottery.odds(1, 5), _CustomLottery)
    _ = custom_lot
    lot_configured = assert_type(
        lot.winner(lambda: "win").loser(lambda: "lose"),
        Lottery,
    )
    _one = lot_configured.choose()
    _many = assert_type(lot_configured.choose(5), list[Any])
    _call_one = lot_configured()
    _call_many = assert_type(lot_configured(3), list[Any])
    with (
        Lottery.always_win() as f1,
        Lottery.always_lose() as f2,
        Lottery.fix([True, False]) as f3,
        Lottery.force_result_with(lambda c, _o: c > 0) as f4,
    ):
        assert_type(f1, LotteryFake)
        assert_type(f2, LotteryFake)
        assert_type(f3, LotteryFake)
        assert_type(f4, LotteryFake)
    assert_type(Lottery.determine_results_normally(), None)

    def _configure(exceptions: ExceptionHandler) -> None:
        def _report_any(exc: Exception) -> None:
            return None

        def _report_domain(exc: _SampleDomainError) -> bool:
            return False

        def _render_any(exc: Exception, req: Request) -> Response:
            return json_response({"ok": False}, status_code=400)

        def _render_domain(exc: _SampleDomainError) -> Response:
            return response

        def _respond_cb(resp: Response, exc: Exception, req: Request) -> Response:
            return resp

        assert_type(
            exceptions.report(_report_any).stop(),
            ReportableHandler,
        )
        assert_type(
            exceptions.report(_SampleDomainError, _report_domain),
            ReportableHandler,
        )
        assert_type(exceptions.context(lambda: {"k": "v"}), ExceptionHandler)
        assert_type(exceptions.dont_report_duplicates(), ExceptionHandler)
        assert_type(exceptions.level(HttpException, logging.WARNING), ExceptionHandler)
        assert_type(exceptions.dont_report([_SampleDomainError]), ExceptionHandler)
        assert_type(
            exceptions.dont_report_when(lambda exc: isinstance(exc, ValueError)),
            ExceptionHandler,
        )
        assert_type(exceptions.stop_ignoring(HttpException), ExceptionHandler)
        assert_type(
            exceptions.render(_render_any),
            ExceptionHandler,
        )
        assert_type(
            exceptions.render(_SampleDomainError, _render_domain),
            ExceptionHandler,
        )
        assert_type(
            exceptions.should_render_json_when(lambda req, exc: req.is_("api/*")),
            ExceptionHandler,
        )
        assert_type(
            exceptions.respond(_respond_cb),
            ExceptionHandler,
        )
        assert_type(
            exceptions.throttle(lambda exc: lim_by if isinstance(exc, HttpException) else lot),
            ExceptionHandler,
        )
        assert_type(exceptions.should_report(RuntimeError("x")), bool)

    assert_type(app.with_exceptions(_configure), Application)
    assert_type(await app.exception_handler.ashould_report(RuntimeError("x")), bool)
    assert_type(report("notice"), None)
    assert_type(await areport(RuntimeError("async-notice")), None)

    _ = (
        lim_mins,
        lim_hr,
        lim_hrs,
        lim_day,
        lim_days,
        lim_none,
        _one,
        _many,
        _call_one,
        _call_many,
    )
