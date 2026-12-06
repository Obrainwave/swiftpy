from __future__ import annotations

import io
from types import SimpleNamespace
from typing import Any, assert_type

import pytest

from swiftpy import (
    BatchInProgressException,
    ConnectionException,
    DeferredCallback,
    FakeSequence,
    Http,
    HttpBatch,
    HttpClientException,
    HttpClientManager,
    HttpFake,
    HttpPool,
    HttpRequest,
    HttpResponse,
    PendingRequest,
    RequestException,
    deferred_scope,
)
from swiftpy.http.response import ResponseHeaders


async def _verify_v047_http_client_static_types() -> None:
    """Static type-checker contract for v0.4.7 outbound HTTP client APIs."""
    with Http.fake() as fake:
        assert_type(fake, HttpFake)
        assert_type(Http.is_faked(), bool)
        assert_type(Http.response({"id": 1}, status=200), HttpResponse)
        assert_type(Http.sequence(), FakeSequence)

        pending = assert_type(
            Http.base_url("https://api.example.com")
            .with_url_parameters({"v": "1"})
            .with_query_parameters({"page": 1})
            .with_headers({"X-A": "1"})
            .with_header("X-B", "2")
            .replace_headers({"X-C": "3"})
            .accept("application/json")
            .accept_json()
            .with_basic_auth("u", "p")
            .with_digest_auth("u", "p")
            .with_token("tok")
            .timeout(5)
            .connect_timeout(2)
            .retry(3, 100)
            .truncate_exceptions_at(200)
            .dont_truncate_exceptions()
            .with_options({"allow_redirects": False})
            .with_request_middleware(lambda req: req)
            .with_response_middleware(lambda res: res)
            .with_middleware(lambda req: req)
            .as_json()
            .as_form()
            .as_multipart()
            .content_type("application/json")
            .with_body(b"{}", "application/json")
            .attach("f", b"bytes", "f.txt"),
            PendingRequest,
        )

        resp = assert_type(await pending.get("/users"), HttpResponse)
        assert_type(resp.body(), str)
        assert_type(resp.content(), bytes)
        assert_type(resp.json(), Any)
        assert_type(resp.json("user.name", "fallback"), Any)
        assert_type(resp.object(), Any)
        assert_type(resp.collect(), list[Any])
        assert_type(resp.collect("items"), list[Any])
        assert_type(resp.resource(), io.BytesIO)
        assert_type(resp.status(), int)
        assert_type(resp.reason(), str)
        assert_type(resp.effective_uri(), str)
        assert_type(resp.request(), HttpRequest | None)
        assert_type(resp.successful(), bool)
        assert_type(resp.redirect(), bool)
        assert_type(resp.failed(), bool)
        assert_type(resp.client_error(), bool)
        assert_type(resp.server_error(), bool)
        assert_type(resp.ok(), bool)
        assert_type(resp.created(), bool)
        assert_type(resp.accepted(), bool)
        assert_type(resp.no_content(), bool)
        assert_type(resp.moved_permanently(), bool)
        assert_type(resp.found(), bool)
        assert_type(resp.bad_request(), bool)
        assert_type(resp.unauthorized(), bool)
        assert_type(resp.payment_required(), bool)
        assert_type(resp.forbidden(), bool)
        assert_type(resp.not_found(), bool)
        assert_type(resp.request_timeout(), bool)
        assert_type(resp.conflict(), bool)
        assert_type(resp.unprocessable_entity(), bool)
        assert_type(resp.too_many_requests(), bool)
        assert_type(resp.header("Content-Type"), str)
        assert_type(resp.headers(), ResponseHeaders)
        assert_type(
            resp.throw().throw_if(False).throw_unless(True).throw_if_status(404).throw_unless_status(200).throw_if_server_error().throw_if_client_error().on_error(lambda _r: None),
            HttpResponse,
        )
        assert_type(resp.throw(lambda r, e: (r.status(), e.response)), HttpResponse)
        assert_type(await resp.on_error_async(lambda _r: None), HttpResponse)
        assert_type(resp.to_exception(), RequestException | None)
        assert_type(resp.with_header("X-R", "1"), HttpResponse)

        # Typed retry, middleware, fake, and macro callbacks (including 0/1-arg & narrowed exceptions)
        _retry_cb_req = assert_type(
            Http.retry(
                2,
                lambda attempt, _exc: attempt * 10.0,
                when=lambda exc, req: isinstance(exc, ConnectionException)
                and bool(req.with_token("new")),
            ),
            PendingRequest,
        )
        _retry_1arg = assert_type(
            Http.retry(2, lambda attempt: attempt * 10.0, when=lambda _exc: True),
            PendingRequest,
        )
        _retry_0arg = assert_type(
            Http.retry(2, lambda: 5.0, when=lambda: False),
            PendingRequest,
        )

        def _narrow_when(exc: HttpClientException, req: PendingRequest) -> bool:
            _ = req
            return isinstance(exc, RequestException)

        _retry_narrow = assert_type(
            Http.retry(2, 10, when=_narrow_when),
            PendingRequest,
        )
        _raw_fake = assert_type(Http.fake({"*": {"ok": True}}), HttpFake)
        _raw_fake.restore()
        _seq_raw = assert_type(Http.sequence().when_empty({"fallback": True}), FakeSequence)
        _timeout_none = assert_type(Http.timeout(None).connect_timeout(None), PendingRequest)
        _req_bytearray = assert_type(
            HttpRequest(resp.to_httpx().request).with_body(bytearray(b"abc")),
            HttpRequest,
        )
        assert_type(resp.throw_if(False, lambda: None), HttpResponse)
        assert_type(resp.throw_unless(True, lambda: None), HttpResponse)
        _mw_req = assert_type(
            Http.with_request_middleware(lambda r: r.with_header("X-Req", "1"))
            .with_response_middleware(lambda r: r.with_header("X-Res", "1")),
            PendingRequest,
        )
        fake.assert_sent(lambda r: r.method() == "GET")
        fake.assert_sent(lambda r, res: r.url() != "" and not isinstance(res, Exception))
        if bool(0):
            _macro_res = assert_type(Http.call_macro("missing"), Any)
            _ = _macro_res
        _ = (
            _retry_cb_req,
            _retry_1arg,
            _retry_0arg,
            _retry_narrow,
            _seq_raw,
            _timeout_none,
            _req_bytearray,
            _mw_req,
        )

        pool_res = assert_type(
            await Http.pool(
                lambda pool: [
                    pool.as_("first").get("https://example.com/1"),
                    pool.post("https://example.com/2", {"a": 1}),
                ],
                concurrency=2,
            ),
            dict[int | str, HttpResponse | HttpClientException],
        )
        _ = pool_res

        batch = assert_type(
            Http.batch(
                lambda b: [
                    b.as_("one").get("https://example.com/1"),
                    b.get("https://example.com/2"),
                ]
            )
            .before(lambda b: None)
            .progress(lambda b, k, r: None)
            .then(lambda b, res: None)
            .catch(lambda b, k, err: None)
            .finally_(lambda b, res: None)
            .concurrency(3),
            HttpBatch,
        )
        assert_type(batch.total_requests, int)
        assert_type(batch.pending_requests, int)
        assert_type(batch.failed_requests, int)
        assert_type(batch.processed_requests(), int)
        assert_type(batch.finished(), bool)
        assert_type(batch.cancelled(), bool)
        assert_type(batch.has_failures(), bool)
        batch_unlimited = assert_type(
            Http.batch(lambda b: [b.get("https://example.com/u")]).concurrency(None),
            HttpBatch,
        )
        _ = batch_unlimited
        assert_type(
            await batch.send(),
            dict[int | str, HttpResponse | HttpClientException],
        )

        async with deferred_scope():
            cb = assert_type(
                Http.batch(lambda b: [b.get("https://example.com/3")]).defer(),
                DeferredCallback,
            )
            _ = cb

    _ = (
        BatchInProgressException,
        ConnectionException,
        HttpClientManager,
        HttpPool,
        SimpleNamespace,
    )


@pytest.mark.asyncio
async def test_v047_http_client_typing_runtime_smoke() -> None:
    await _verify_v047_http_client_static_types()
