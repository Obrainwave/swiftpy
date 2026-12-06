from __future__ import annotations

import httpx
import pytest

from swiftpy import ConnectionException, Http
from swiftpy.http.client.uri_template import (
    expand_uri_template,
    join_base_url,
    merge_query_params,
    validate_url,
)


def test_uri_template_expansion_levels_1_to_4() -> None:
    # Insight item 2: reserved + simple segments
    expanded = expand_uri_template(
        "{+endpoint}/{page}/{version}/{topic}",
        {
            "endpoint": "https://swiftpy.dev",
            "page": "docs",
            "version": "0.4.7",
            "topic": "http-client",
        },
    )
    assert expanded == "https://swiftpy.dev/docs/0.4.7/http-client"

    # Encoded vs reserved vs prefix vs explode vs query operators
    assert (
        expand_uri_template(
            "https://example.com/{slug}{?q,tags*}",
            {"slug": "hello world", "q": "a&b", "tags": ["py", "async"]},
        )
        == "https://example.com/hello%20world?q=a%26b&tags=py&tags=async"
    )
    assert (
        expand_uri_template(
            "https://example.com{/segments*}{;params}{#frag}",
            {
                "segments": ["v1", "users"],
                "params": {"a": 1, "b": True},
                "frag": "sec/1",
            },
        )
        == "https://example.com/v1/users;params=a,1,b,true#sec/1"
    )
    assert (
        expand_uri_template(
            "https://example.com/{word:3}/{.ext}{&extra}",
            {"word": "abcdef", "ext": "json", "extra": None},
        )
        == "https://example.com/abc/.json"
    )


def test_uri_template_rejects_malformed_and_dangerous_inputs() -> None:
    with pytest.raises(ValueError, match="Malformed URI template"):
        expand_uri_template("https://example.com/{unclosed", {"unclosed": "1"})

    with pytest.raises(ValueError, match="Empty URI template"):
        expand_uri_template("https://example.com/{}", {})

    with pytest.raises(ValueError, match="Unsupported reserved"):
        expand_uri_template("https://example.com/{=x}", {"x": "1"})

    with pytest.raises(ValueError, match="control characters"):
        expand_uri_template("https://example.com/{x}", {"x": "bad\r\nheader"})

    with pytest.raises(ValueError, match="prefix modifier"):
        expand_uri_template("https://example.com/{items:2}", {"items": ["a", "b"]})

    with pytest.raises(ValueError, match="maximum length"):
        expand_uri_template("https://example.com/{big}", {"big": "a" * 33_000})


def test_join_base_url_preserves_prefix_and_blocks_ssrf_schemes() -> None:
    assert (
        join_base_url("https://api.example.com/v1", "/users")
        == "https://api.example.com/v1/users"
    )
    assert (
        join_base_url("https://api.example.com/v1/", "users?active=1")
        == "https://api.example.com/v1/users?active=1"
    )
    assert join_base_url("https://github.com", "/") == "https://github.com/"
    assert (
        join_base_url("https://api.example.com/v1", "https://other.test/hook")
        == "https://other.test/hook"
    )
    assert (
        join_base_url("https://api.example.com/v1", "?page=2")
        == "https://api.example.com/v1?page=2"
    )

    for bad in ("file:///etc/passwd", "ftp://files.test/a", "gopher://127.0.0.1:70"):
        with pytest.raises(ValueError, match="Unsupported URL scheme"):
            validate_url(bad)

    with pytest.raises(ValueError, match="Protocol-relative"):
        join_base_url("https://api.example.com", "//evil.test/steal")

    with pytest.raises(ValueError, match="control characters"):
        validate_url("https://example.com/path\x00")


def test_merge_query_params_precedence_and_validation() -> None:
    merged = merge_query_params(
        "https://example.com/users?role=admin&page=1",
        {"page": 2, "active": True, "tags": ["a", "b"]},
        "limit=10&page=3",
    )
    assert (
        merged
        == "https://example.com/users?role=admin&page=3&active=true&tags=a&tags=b&limit=10"
    )

    # None removes an existing query parameter cleanly
    cleared = merge_query_params(
        "https://example.com/users?role=admin&page=1",
        {"role": None},
    )
    assert cleared == "https://example.com/users?page=1"

    with pytest.raises(ValueError, match="control characters"):
        merge_query_params("https://example.com/users", {"bad": "x\ny"})


def test_uri_template_and_url_edge_cases() -> None:
    # Missing & empty template variables + Unicode & reserved characters
    assert (
        expand_uri_template(
            "https://example.com/{present}/{missing}{?empty,uni}",
            {"present": "ok", "empty": "", "uni": "café"},
        )
        == "https://example.com/ok/?empty=&uni=caf%C3%A9"
    )

    # Invalid variable names & malformed percent encoding
    with pytest.raises(ValueError, match="Invalid URI template variable"):
        expand_uri_template("https://example.com/{bad-name!}", {"bad-name!": "1"})

    # IPv6 & userinfo URLs, invalid ports, fragment preservation
    assert validate_url("http://[::1]:8080/api") == "http://[::1]:8080/api"
    assert (
        validate_url("https://user:pass@api.example.com/v1")
        == "https://user:pass@api.example.com/v1"
    )
    with pytest.raises(ValueError):
        validate_url("https://example.com:99999/bad")

    merged_frag = merge_query_params(
        "https://[::1]:8080/search?a=1#results",
        {"b": 2},
    )
    assert merged_frag == "https://[::1]:8080/search?a=1&b=2#results"


@pytest.mark.asyncio
async def test_redirect_to_unsupported_scheme_fails_with_connection_exception() -> None:
    def evil_redirect(req: httpx.Request) -> httpx.Response:
        return httpx.Response(302, headers={"Location": "file:///etc/passwd"})

    with pytest.raises(ConnectionException):
        await Http.with_options({"transport": httpx.MockTransport(evil_redirect)}).get(
            "https://api.test/redirect"
        )


def test_uri_template_rfc6570_and_url_joining_audit_fixes() -> None:
    # Percent-encoded varname preserved literally without double-encoding
    assert expand_uri_template("{?a%20b}", {"a%20b": "1"}) == "?a%20b=1"
    # Exploded ';' operator respects ifemp="" on empty values
    assert expand_uri_template("{;keys*}", {"keys": {"a": "", "b": "2"}}) == ";a;b=2"
    assert expand_uri_template("{;vals*}", {"vals": ["", "x"]}) == ";vals;vals=x"
    # Mapping keys under '+' preserve valid %XX triplets
    assert expand_uri_template("{+m*}", {"m": {"k%201": "v%202"}}) == "k%201=v%202"
    # join_base_url preserves base query params and merges relative query params
    assert (
        join_base_url("https://api.test/v1?ver=2", "/users")
        == "https://api.test/v1/users?ver=2"
    )
    assert (
        join_base_url("https://api.test/v1?ver=2", "/users?page=3")
        == "https://api.test/v1/users?ver=2&page=3"
    )
    # validate_url rejects leading/trailing whitespace
    with pytest.raises(ValueError, match="whitespace"):
        validate_url(" https://example.com ")
    # merge_query_params leaves URL untouched for empty sources
    assert (
        merge_query_params("https://api.test/x?q=a%20b", {}, "")
        == "https://api.test/x?q=a%20b"
    )
