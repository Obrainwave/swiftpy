from __future__ import annotations

from typing import Any

import pytest

from swiftpy.http.request import Request


def _make_request(
    path: str = "/",
    headers: list[tuple[bytes, bytes]] | None = None,
    query_string: bytes = b"",
) -> Request:
    scope: dict[str, Any] = {
        "type": "http",
        "method": "GET",
        "path": path,
        "query_string": query_string,
        "headers": headers or [],
    }

    async def dummy_receive() -> dict[str, Any]:
        return {"type": "http.request", "body": b"", "more_body": False}

    return Request(scope, dummy_receive)


def test_request_is_wildcard_matching_and_validation() -> None:
    admin_req = _make_request("/admin/users/42")
    assert admin_req.is_("admin/*") is True
    assert admin_req.is_("/admin/*") is True
    assert admin_req.is_("api/*", "admin/users/*") is True
    assert admin_req.is_("api/*") is False
    assert admin_req.is_("") is False

    root_req = _make_request("/")
    assert root_req.is_("/") is True
    assert root_req.is_("*") is True

    bad_pattern: Any = 123
    with pytest.raises(TypeError, match="strings"):
        admin_req.is_(bad_pattern)

    with pytest.raises(ValueError, match="maximum length"):
        admin_req.is_("a" * 4097)


def test_request_is_json_and_ajax() -> None:
    json_req = _make_request(headers=[(b"content-type", b"application/json; charset=utf-8")])
    assert json_req.is_json() is True

    problem_json = _make_request(headers=[(b"content-type", b"application/problem+json")])
    assert problem_json.is_json() is True

    form_req = _make_request(headers=[(b"content-type", b"application/x-www-form-urlencoded")])
    assert form_req.is_json() is False

    ajax_req = _make_request(headers=[(b"X-Requested-With", b"XMLHttpRequest")])
    assert ajax_req.ajax() is True

    non_ajax = _make_request(headers=[(b"X-Requested-With", b"Fetch")])
    assert non_ajax.ajax() is False


def test_request_accept_header_content_negotiation() -> None:
    missing_accept = _make_request()
    assert missing_accept.accepts_any_content_type() is True
    assert missing_accept.wants_json() is False
    assert missing_accept.prefers_html() is False
    assert missing_accept.expects_json() is False

    wildcard_accept = _make_request(headers=[(b"accept", b"*/*")])
    assert wildcard_accept.accepts_any_content_type() is True
    assert wildcard_accept.expects_json() is False

    ajax_wildcard = _make_request(
        headers=[(b"x-requested-with", b"XMLHttpRequest"), (b"accept", b"*/*")]
    )
    assert ajax_wildcard.expects_json() is True

    ajax_html = _make_request(
        headers=[(b"x-requested-with", b"XMLHttpRequest"), (b"accept", b"text/html")]
    )
    assert ajax_html.expects_json() is False
    assert ajax_html.prefers_html() is True

    json_preferred = _make_request(
        headers=[(b"accept", b"text/html;q=0.5, application/vnd.api+json;q=0.9")]
    )
    assert json_preferred.wants_json() is True
    assert json_preferred.prefers_html() is False
    assert json_preferred.expects_json() is True

    browser_default = _make_request(
        headers=[
            (
                b"accept",
                b"text/html,application/xhtml+xml,application/xml;q=0.9,*/*;q=0.8",
            )
        ]
    )
    assert browser_default.accepts_any_content_type() is False
    assert browser_default.prefers_html() is True
    assert browser_default.wants_json() is False
    assert browser_default.expects_json() is False

    specificity_tiebreak = _make_request(
        headers=[(b"accept", b"text/*, text/html")]
    )
    assert specificity_tiebreak.prefers_html() is True

    zero_q_excluded = _make_request(
        headers=[(b"accept", b"text/html;q=0, application/json;q=0.5")]
    )
    assert zero_q_excluded.prefers_html() is False
    assert zero_q_excluded.wants_json() is True

    malformed_q_ignored = _make_request(
        headers=[(b"accept", b"text/html;q=invalid, application/json;q=0.8")]
    )
    assert malformed_q_ignored.wants_json() is True


def test_request_is_trailing_slash_and_query_string() -> None:
    trailing = _make_request("/admin/users/")
    assert trailing.is_("admin/users") is False
    assert trailing.is_("admin/users/") is True
    assert trailing.is_("admin/users/*") is True

    no_trailing = _make_request(
        "/admin/users",
        query_string=b"next=api/secret&tag=a",
    )
    assert no_trailing.is_("admin/users/") is False
    assert no_trailing.is_("admin/users") is True
    assert no_trailing.is_("api/*") is False


def test_request_is_json_case_insensitive_and_suffixes() -> None:
    upper_json = _make_request(headers=[(b"content-type", b"APPLICATION/JSON")])
    assert upper_json.is_json() is True

    vnd_json = _make_request(headers=[(b"Content-Type", b"Application/Vnd.Api+Json")])
    assert vnd_json.is_json() is True


def test_request_accept_wildcards_exclusions_ties_duplicates_and_empty() -> None:
    upper_accept = _make_request(headers=[(b"accept", b"APPLICATION/JSON")])
    assert upper_accept.wants_json() is True
    assert upper_accept.prefers_html() is False

    app_wildcard = _make_request(headers=[(b"accept", b"application/*")])
    assert app_wildcard.wants_json() is False
    assert app_wildcard.prefers_html() is False
    assert app_wildcard.accepts_any_content_type() is False

    text_wildcard = _make_request(headers=[(b"accept", b"text/*")])
    assert text_wildcard.prefers_html() is False
    assert text_wildcard.wants_json() is False
    assert text_wildcard.accepts_any_content_type() is False

    text_wildcard_with_html = _make_request(headers=[(b"accept", b"text/*, text/html")])
    assert text_wildcard_with_html.prefers_html() is True

    html_excluded_only = _make_request(headers=[(b"accept", b"text/html;q=0")])
    assert html_excluded_only.prefers_html() is False
    assert html_excluded_only.wants_json() is False
    assert html_excluded_only.accepts_any_content_type() is False

    json_excluded = _make_request(
        headers=[(b"accept", b"application/json;q=0, text/html;q=0.5")]
    )
    assert json_excluded.wants_json() is False
    assert json_excluded.expects_json() is False
    assert json_excluded.prefers_html() is True

    equal_q_wildcard = _make_request(headers=[(b"accept", b"*/*, application/json")])
    assert equal_q_wildcard.wants_json() is True
    assert equal_q_wildcard.accepts_any_content_type() is False

    equal_q_order_json_first = _make_request(
        headers=[(b"accept", b"application/json, text/html")]
    )
    assert equal_q_order_json_first.wants_json() is True
    assert equal_q_order_json_first.prefers_html() is False

    equal_q_order_html_first = _make_request(
        headers=[(b"accept", b"text/html, application/json")]
    )
    assert equal_q_order_html_first.prefers_html() is True
    assert equal_q_order_html_first.wants_json() is False

    param_specificity = _make_request(
        headers=[(b"accept", b"application/json, text/html;level=1")]
    )
    assert param_specificity.prefers_html() is True

    dup_q_headers = _make_request(
        headers=[
            (b"accept", b"application/xml;q=0.4"),
            (b"accept", b"text/html;q=0.9"),
        ]
    )
    assert dup_q_headers.prefers_html() is True

    dup_equal_q_headers = _make_request(
        headers=[
            (b"accept", b"application/json"),
            (b"accept", b"text/html"),
        ]
    )
    assert dup_equal_q_headers.wants_json() is True

    empty_accept = _make_request(headers=[(b"accept", b"")])
    whitespace_accept = _make_request(headers=[(b"accept", b"   ")])
    for req in (empty_accept, whitespace_accept):
        assert req.accepts_any_content_type() is True
        assert req.wants_json() is False
        assert req.prefers_html() is False
        assert req.expects_json() is False

    ajax_empty_accept = _make_request(
        headers=[(b"x-requested-with", b"XMLHttpRequest"), (b"accept", b"")]
    )
    assert ajax_empty_accept.expects_json() is True


def test_request_accept_entries_are_cached_per_request() -> None:
    req = _make_request(
        headers=[(b"accept", b"text/html, application/json;q=0.8, */*;q=0.1")]
    )
    first = req._accept_entries()
    assert req.prefers_html() is True
    assert req.expects_json() is False
    assert req.wants_json() is False
    second = req._accept_entries()
    assert first is second
