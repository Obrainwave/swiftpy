from __future__ import annotations

import json
from types import SimpleNamespace
from typing import Any

import httpx
import pytest

from swiftpy import HttpResponse
from swiftpy.http.response import ResponseHeaders


def _make_response(
    status: int = 200,
    *,
    body: bytes | str = "",
    headers: list[tuple[str, str]] | None = None,
    url: str = "https://api.example.com/resource",
) -> HttpResponse:
    req = httpx.Request("GET", url)
    content = body.encode("utf-8") if isinstance(body, str) else body
    raw = httpx.Response(
        status_code=status,
        headers=headers or [],
        content=content,
        request=req,
    )
    return HttpResponse(raw)


def test_response_inspection_json_object_collect_resource_and_indexing() -> None:
    payload = {
        "user": {"id": 42, "name": "Ada", "roles": ["admin", "dev"]},
        "meta": {"count": 2},
    }
    resp = _make_response(
        200,
        body=json.dumps(payload),
        headers=[
            ("Content-Type", "application/json"),
            ("Set-Cookie", "a=1; Path=/"),
            ("Set-Cookie", "b=2; HttpOnly"),
        ],
    )

    assert resp.status() == 200
    assert resp.reason() == "OK"
    assert resp.effective_uri() == "https://api.example.com/resource"
    assert resp.body() == json.dumps(payload)
    assert resp.content() == json.dumps(payload).encode("utf-8")
    assert resp.json() == payload
    assert resp.json("user.name") == "Ada"
    assert resp.json("user.roles.1") == "dev"
    assert resp.json("user.missing", "fallback") == "fallback"

    obj = resp.object()
    assert isinstance(obj, SimpleNamespace)
    assert obj.user.id == 42
    assert obj.user.name == "Ada"
    assert obj.user.roles == ["admin", "dev"]

    assert resp.collect("user.roles") == ["admin", "dev"]
    assert resp.collect("missing") == []

    # Mutating collected list must not mutate cached JSON
    collected = resp.collect("user.roles")
    collected.append("mutated")
    assert resp.json("user.roles") == ["admin", "dev"]

    # Independent seekable BytesIO streams
    stream1 = resp.resource()
    stream2 = resp.resource()
    assert stream1.read(4) == b'{"us'
    assert stream2.read(4) == b'{"us'

    # Dict-style indexing & containment
    assert resp["user"]["name"] == "Ada"
    assert "user" in resp
    assert "unknown" not in resp

    # Case-insensitive & multi-value headers with defensive copy
    assert resp.header("content-type") == "application/json"
    assert resp.header("X-Missing") == ""
    assert resp.has_header("SET-COOKIE")
    hdrs = resp.headers()
    assert isinstance(hdrs, ResponseHeaders)
    assert hdrs.getlist("set-cookie") == ["a=1; Path=/", "b=2; HttpOnly"]
    hdrs["X-Local"] = "1"
    assert not resp.has_header("X-Local")


def test_response_empty_and_malformed_json_behavior() -> None:
    empty = _make_response(204, body="")
    assert empty.json() is None
    assert empty.json("missing", "def") == "def"
    assert empty.object() is None
    assert empty.collect() == []
    assert "anything" not in empty
    with pytest.raises(TypeError, match="empty"):
        _ = empty["x"]

    html_error = _make_response(502, body="<html>Bad Gateway</html>")
    with pytest.raises(json.JSONDecodeError):
        html_error.json()


def test_response_status_predicates_and_immutability() -> None:
    cases: list[tuple[int, str]] = [
        (200, "ok"),
        (201, "created"),
        (202, "accepted"),
        (204, "no_content"),
        (301, "moved_permanently"),
        (302, "found"),
        (400, "bad_request"),
        (401, "unauthorized"),
        (402, "payment_required"),
        (403, "forbidden"),
        (404, "not_found"),
        (408, "request_timeout"),
        (409, "conflict"),
        (422, "unprocessable_entity"),
        (429, "too_many_requests"),
        (500, "server_error"),
        (503, "server_error"),
    ]
    all_predicates = {name for _, name in cases}
    for code, expected in cases:
        resp = _make_response(code)
        assert getattr(resp, expected)() is True
        for other in all_predicates - {expected}:
            assert getattr(resp, other)() is False
        assert resp.successful() is (200 <= code < 300)
        assert resp.redirect() is (300 <= code < 400)
        assert resp.failed() is (code >= 400)
        assert resp.client_error() is (400 <= code < 500)
        assert resp.server_error() is (code >= 500)

    original = _make_response(200, headers=[("X-Orig", "1")])
    modified = original.with_header("X-Added", "2").with_headers({"X-More": "3"})
    assert not original.has_header("X-Added")
    assert modified.header("X-Orig") == "1"
    assert modified.header("x-added") == "2"
    assert modified.header("X-More") == "3"

    removed = modified.without_header("X-Added")
    assert not removed.has_header("X-Added")
    assert modified.has_header("X-Added")

    with pytest.raises(ValueError, match="CR or LF"):
        original.with_header("X-Bad", "val\r\nInjected: 1")


def test_response_scalars_root_arrays_non_utf8_duplicate_headers_and_uncommon_statuses() -> None:
    arr_resp = _make_response(200, body="[10, 20, 30]")
    assert arr_resp.json() == [10, 20, 30]
    assert arr_resp[0] == 10
    assert 20 in arr_resp
    assert arr_resp.collect() == [10, 20, 30]

    empty_obj: dict[str, Any] = {}
    scalar_cases: tuple[tuple[str, Any], ...] = (
        ("true", True),
        ("null", None),
        ('"hello"', "hello"),
        ("42", 42),
        ("{}", empty_obj),
    )
    for scalar_raw, expected in scalar_cases:
        scalar_resp = _make_response(200, body=scalar_raw)
        assert scalar_resp.json() == expected
        if isinstance(expected, dict):
            assert scalar_resp.collect() == [{}]
        else:
            with pytest.raises(TypeError):
                _ = scalar_resp["key"]

    dup_resp = _make_response(
        304,
        body="",
        headers=[("X-Tag", "alpha"), ("X-Tag", "beta")],
    )
    assert dup_resp.redirect()
    assert dup_resp.headers().getlist("x-tag") == ["alpha", "beta"]

    non_utf8 = _make_response(418, body=b"\xff\xfe\x80raw")
    assert non_utf8.content() == b"\xff\xfe\x80raw"
    assert "\ufffd" in non_utf8.body()
    assert non_utf8.client_error()

    edge_599 = _make_response(599, body="edge")
    assert edge_599.server_error() and edge_599.failed()


def test_response_audit_contains_non_json_cache_immutability_and_header_sync() -> None:
    html = _make_response(200, body="<html>hello</html>", headers=[("Content-Type", "text/html")])
    assert ("error" in html) is False

    # Mutating returned json() dict must not corrupt cached response JSON or object()
    resp = _make_response(200, body='{"user": {"name": "Ada"}}')
    d = resp.json()
    d["user"]["name"] = "Mutated"
    d["injected"] = True
    assert resp.json("user.name") == "Ada"
    assert "injected" not in resp
    assert resp.object().user.name == "Ada"

    # with_header() / without_header() stay synchronized with to_httpx().headers
    updated = resp.with_header("X-Added", "2")
    assert updated.header("X-Added") == "2"
    assert updated.to_httpx().headers.get("x-added") == "2"
    removed = updated.without_header("X-Added")
    assert removed.to_httpx().headers.get("x-added") is None

    # 0-arg callback on throw_if() and throw_unless()
    err = _make_response(500, body="boom")
    called: list[str] = []
    with pytest.raises(Exception, match="500"):
        err.throw_if(True, lambda: called.append("if"))
    with pytest.raises(Exception, match="500"):
        err.throw_unless(False, lambda: called.append("unless"))
    assert called == ["if", "unless"]
