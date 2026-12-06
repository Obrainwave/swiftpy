from __future__ import annotations

import asyncio

import pytest

from swiftpy import ConnectionException, Http, HttpFake, HttpRequest, HttpResponse


@pytest.mark.asyncio
async def test_http_fake_patterns_sequences_and_assertions() -> None:
    with Http.fake(
        {
            "github.com/*": Http.response({"repo": "swiftpy"}, status=200),
            "https://api.example.com/seq": Http.sequence()
            .push({"step": 1}, status=200)
            .push_status(503)
            .push_connection_error("timed out")
            .when_empty(Http.response({"step": "done"}, status=200)),
            "https://api.example.com/dynamic": lambda req: Http.response(
                {"method": req.method(), "hdr": req.header("X-Ping")}, status=201
            ),
        }
    ) as fake:
        assert Http.is_faked() is True

        r1 = await Http.get("https://github.com/obrainwave/swiftpy")
        assert r1.ok() and r1["repo"] == "swiftpy"

        s1 = await Http.get("https://api.example.com/seq")
        assert s1["step"] == 1
        s2 = await Http.get("https://api.example.com/seq")
        assert s2.status() == 503
        with pytest.raises(ConnectionException, match="timed out"):
            await Http.get("https://api.example.com/seq")
        s4 = await Http.get("https://api.example.com/seq")
        assert s4["step"] == "done"

        d1 = await Http.with_header("X-Ping", "pong").post(
            "https://api.example.com/dynamic", {"payload": 1}
        )
        assert d1.created() and d1["hdr"] == "pong"

        fake.assert_sent_count(6)
        fake.assert_sent(
            lambda req: req.url() == "https://github.com/obrainwave/swiftpy"
        )
        fake.assert_sent(
            lambda req, res: req.method() == "POST"
            and not isinstance(res, Exception)
            and res.created()
        )
        fake.assert_not_sent(lambda req: "forbidden.test" in req.url())

    assert Http.is_faked() is False


@pytest.mark.asyncio
async def test_http_fake_prevent_stray_requests_and_nothing_sent() -> None:
    async with Http.fake(
        {"https://allowed.test/*": Http.response({"ok": True})}
    ).prevent_stray_requests() as fake:
        fake.assert_nothing_sent()
        ok = await Http.get("https://allowed.test/ping")
        assert ok["ok"] is True

        with pytest.raises(RuntimeError, match="Stray HTTP request prevented"):
            await Http.get("https://unexpected.test/leak")

        fake.reset()
        fake.assert_nothing_sent()


@pytest.mark.asyncio
async def test_http_fake_contextvar_isolation_across_concurrent_tasks() -> None:
    async def _worker(task_id: int) -> str:
        async with Http.fake(
            {"https://worker.test/*": Http.response({"id": task_id})}
        ) as fake:
            await asyncio.sleep(0.005 * ((task_id % 3) + 1))
            res = await Http.get(f"https://worker.test/items/{task_id}")
            fake.assert_sent_count(1)
            fake.assert_sent(
                lambda req: isinstance(req, HttpRequest) and f"/items/{task_id}" in req.url()
            )
            return str(res["id"])

    results = await asyncio.gather(*(_worker(i) for i in range(20)))
    assert results == [str(i) for i in range(20)]
    assert HttpFake.get_active() is None


@pytest.mark.asyncio
async def test_http_fake_precedence_nested_exhaustion_callback_error_and_reset() -> None:
    class _FakeCallbackBoomError(RuntimeError):
        pass

    seq = Http.sequence().push({"n": 1}).push({"n": 2})

    def _boom(_req: HttpRequest) -> HttpResponse:
        raise _FakeCallbackBoomError("callback failed")

    with Http.fake(
        {
            "https://api.test/exact?x=1": Http.response({"match": "exact"}),
            "https://api.test/*": Http.response({"match": "first-wildcard"}),
            "https://api.test/ex*": Http.response({"match": "second-wildcard"}),
            "https://api.test/seq": seq,
            "https://api.test/boom": _boom,
        }
    ) as outer_fake:
        # Exact pattern takes precedence over wildcard registered before/after
        r_exact = await Http.get("https://api.test/exact?x=1")
        assert r_exact["match"] == "exact"

        # First matching wildcard wins for overlapping patterns
        r_wild = await Http.get("https://api.test/example")
        assert r_wild["match"] == "first-wildcard"

        # Sequence pops item 1, reset() clears recorded without wiping item 2, exhaustion raises
        s1 = await Http.get("https://api.test/seq")
        assert s1["n"] == 1
        outer_fake.reset()
        outer_fake.assert_nothing_sent()
        s2 = await Http.get("https://api.test/seq")
        assert s2["n"] == 2
        with pytest.raises(RuntimeError, match="no remaining responses"):
            await Http.get("https://api.test/seq")

        # Dynamic callback exception propagates cleanly
        with pytest.raises(_FakeCallbackBoomError):
            await Http.get("https://api.test/boom")

        # Nested inner fake restores outer fake cleanly on exit
        with Http.fake({"*": Http.response({"match": "inner"})}) as inner_fake:
            r_inner = await Http.get("https://api.test/example")
            assert r_inner["match"] == "inner"
            inner_fake.assert_sent_count(1)

        r_back = await Http.get("https://api.test/example")
        assert r_back["match"] == "first-wildcard"


@pytest.mark.asyncio
async def test_http_fake_audit_case_authority_callable_sequence_raw_bodies_and_redaction() -> None:
    seq = Http.sequence().push({"step": 1}).when_empty({"step": "fallback"})

    with Http.fake(
        {
            "API.EXAMPLE.COM/*": {"ok": True},
            "https://seq.test/run": lambda _req: seq,
            "https://hdr.test/custom": Http.response("err", status=500).with_header("X-Custom", "yes"),
        }
    ).prevent_stray_requests() as fake:
        r_case = await Http.get("https://api.example.com/Users")
        assert r_case.ok() and r_case["ok"] is True

        r_s1 = await Http.get("https://seq.test/run")
        r_s2 = await Http.get("https://seq.test/run")
        assert r_s1["step"] == 1 and r_s2["step"] == "fallback"

        r_hdr = await Http.get("https://hdr.test/custom")
        assert r_hdr.header("X-Custom") == "yes"
        assert r_hdr.to_httpx().headers.get("x-custom") == "yes"

        # Stray error redacts embedded password & sensitive query key
        with pytest.raises(RuntimeError) as stray_err:
            await Http.get("https://alice:TOPSECRET@unmatched.test/x?api_key=KEY999")
        assert "TOPSECRET" not in str(stray_err.value)
        assert "KEY999" not in str(stray_err.value)
        assert "[REDACTED]@unmatched.test" in str(stray_err.value)

        # assert_not_sent failure message redacts sensitive query key
        await Http.get("https://api.example.com/leak?api_key=LEAK123")
        with pytest.raises(AssertionError) as not_sent_err:
            fake.assert_not_sent(lambda req: "/leak" in req.url())
        assert "LEAK123" not in str(not_sent_err.value)
        assert "api_key=[REDACTED]" in str(not_sent_err.value)
