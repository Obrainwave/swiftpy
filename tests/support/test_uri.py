from __future__ import annotations

from typing import Any

import pytest

from swiftpy import Uri, helpers, support
from swiftpy.helpers import helper as helper_module
from swiftpy.support import uri as uri_module


def test_uri_exports_identity_and_value_semantics() -> None:
    assert Uri is uri_module.Uri
    assert support.Uri is Uri
    assert helpers.Uri is Uri
    assert helper_module.Uri is Uri

    u1 = Uri("https://example.com/users?page=1")
    u2 = Uri.of("https://example.com/users?page=1")
    u3 = Uri.of(u1)
    assert u1 == u2
    assert u3 is u1
    assert hash(u1) == hash(u2)
    assert str(u1) == "https://example.com/users?page=1"
    assert u1.value() == "https://example.com/users?page=1"
    assert "Uri(" in repr(u1)
    assert u1 != "https://example.com/users?page=1"


def test_uri_component_inspection() -> None:
    full = Uri("https://alice:secret@example.com:8443/api/v1/users?sort=name&page=2#top")
    assert full.origin() == "https://example.com:8443"
    assert full.scheme() == "https"
    assert full.authority() == "alice:secret@example.com:8443"
    assert full.host() == "example.com"
    assert full.port() == 8443
    assert full.path() == "/api/v1/users"
    assert full.path_segments() == ["api", "v1", "users"]
    assert full.query() == "sort=name&page=2"
    assert full.query_params() == {"sort": "name", "page": "2"}
    assert full.fragment() == "top"

    # Default ports are omitted from origin()
    http_default = Uri("HTTP://Example.COM:80/")
    assert http_default.scheme() == "http"
    assert http_default.host() == "example.com"
    assert http_default.port() == 80
    assert http_default.origin() == "http://example.com"
    assert http_default.path() == "/"
    assert http_default.path_segments() == []

    # IPv6 hosts
    ipv6 = Uri("http://[::1]:8080/health")
    assert ipv6.host() == "::1"
    assert ipv6.port() == 8080
    assert ipv6.origin() == "http://[::1]:8080"

    # Relative URI
    rel = Uri("/users/42?tab=posts#list")
    assert rel.origin() is None
    assert rel.scheme() is None
    assert rel.authority() is None
    assert rel.host() is None
    assert rel.port() is None
    assert rel.path() == "/users/42"
    assert rel.path_segments() == ["users", "42"]
    assert rel.query() == "tab=posts"
    assert rel.fragment() == "list"


def test_uri_query_manipulation_and_immutability() -> None:
    base = Uri("https://example.com/items?sort=asc&page=1#results")

    merged = base.with_query({"sort": "name", "limit": 25})
    assert base.query() == "sort=asc&page=1"
    assert merged.value() == "https://example.com/items?sort=name&page=1&limit=25#results"

    # with_query(None) removes key
    removed_none = merged.with_query({"limit": None})
    assert removed_none.value() == "https://example.com/items?sort=name&page=1#results"

    # with_query_if_missing keeps existing keys and adds missing ones
    if_missing = base.with_query_if_missing({"page": 99, "filter": "active"})
    assert if_missing.value() == "https://example.com/items?sort=asc&page=1&filter=active#results"

    # replace_query swaps the entire query string (and clears when empty)
    replaced = base.replace_query({"page": 1})
    assert replaced.value() == "https://example.com/items?page=1#results"
    assert replaced.replace_query({}).value() == "https://example.com/items#results"

    # push_onto_query works on absent, scalar, repeated, and bracketed array keys
    pushed_new = Uri("https://example.com/items").push_onto_query(
        "filter", ["active", "pending"]
    )
    assert pushed_new.value() == "https://example.com/items?filter=active&filter=pending"
    assert pushed_new.query_params() == {"filter": ["active", "pending"]}

    pushed_more = pushed_new.push_onto_query("filter", "archived")
    assert pushed_more.query_params() == {"filter": ["active", "pending", "archived"]}

    pushed_scalar = Uri("https://example.com/items?filter=open").push_onto_query(
        "filter", ["active", "pending"]
    )
    assert pushed_scalar.query_params() == {"filter": ["open", "active", "pending"]}

    pushed_bracket = Uri("https://example.com/items?filter[0]=open&filter[1]=wait").push_onto_query(
        "filter", "done"
    )
    assert pushed_bracket.query_params() == {"filter": ["open", "wait", "done"]}

    # without_query removes one or many keys cleanly
    assert merged.without_query("page").value() == "https://example.com/items?sort=name&limit=25#results"
    assert base.without_query(["page", "sort"]).value() == "https://example.com/items#results"

    # Nested mappings encode cleanly and round-trip
    nested = Uri("https://example.com/items").with_query(
        {"order": {"column": "id", "dir": "desc"}, "active": True}
    )
    assert nested.query() == "order%5Bcolumn%5D=id&order%5Bdir%5D=desc&active=1"
    assert nested.query_params() == {"order": {"column": "id", "dir": "desc"}, "active": "1"}


def test_uri_security_and_bounds_validation() -> None:
    for bad_uri in (
        "https://example.com/\r\nSet-Cookie: a=1",
        "https://example.com/\x00evil",
        "https://example.com:99999/",
        "https://[::1/",
    ):
        with pytest.raises(ValueError):
            Uri(bad_uri)

    bad_type: Any = 123
    with pytest.raises(TypeError):
        Uri(bad_type)

    # Sparse large index does not pre-allocate massive lists
    sparse = Uri("https://example.com/?items[1000000]=x")
    assert sparse.query_params() == {"items": {"1000000": "x"}}

    # Excessive query params rejected
    many_pairs = "&".join(f"k{i}=v" for i in range(1_001))
    with pytest.raises(ValueError, match="maximum"):
        Uri(f"https://example.com/?{many_pairs}").query_params()

    # Excessive bracket nesting rejected
    deep_key = "a" + "[b]" * 9
    with pytest.raises(ValueError, match="depth"):
        Uri(f"https://example.com/?{deep_key}=1").query_params()

    # Circular dict and invalid query value types rejected
    cyc: dict[str, Any] = {}
    cyc["self"] = cyc
    with pytest.raises(ValueError, match="Circular"):
        Uri("https://example.com").with_query({"loop": cyc})

    with pytest.raises(TypeError):
        Uri("https://example.com").with_query({"raw": b"bytes"})
    with pytest.raises(TypeError):
        Uri("https://example.com").with_query({"tags": {"a", "b"}})
    with pytest.raises(ValueError):
        Uri("https://example.com").with_query({"bad\nkey": "1"})
    with pytest.raises(ValueError):
        Uri("https://example.com").with_query({"ok": "bad\x00val"})
    with pytest.raises(ValueError, match="nested mapping"):
        Uri("https://example.com/?filter[status]=open").push_onto_query("filter", "closed")


def test_uri_repeated_params_encoding_empty_values_ports_and_immutability() -> None:
    # Repeated keys already present in input URI
    repeated = Uri("https://example.com/?tag=python&tag=rust&tag=go")
    assert repeated.query_params() == {"tag": ["python", "rust", "go"]}

    # Encoding/decoding Unicode, +, %, &, =, spaces, reserved chars
    parsed_special = Uri(
        "https://example.com/search?q=hello+world%20%26%20a%3Db&emoji=%F0%9F%9A%80"
    )
    assert parsed_special.query_params() == {
        "q": "hello world & a=b",
        "emoji": "🚀",
    }
    encoded_special = Uri("https://example.com/search").with_query(
        {"q": "a+b & c=d 100%", "lang": "café"}
    )
    assert encoded_special.query() == "q=a%2Bb%20%26%20c%3Dd%20100%25&lang=caf%C3%A9"
    assert encoded_special.query_params() == {"q": "a+b & c=d 100%", "lang": "café"}

    # Empty query value semantics and re-encoding
    assert Uri("https://example.com/?name=").query_params() == {"name": ""}
    assert Uri("https://example.com/?flag").query_params() == {"flag": ""}
    assert Uri("https://example.com/?a=1&&b=2").query_params() == {"a": "1", "b": "2"}
    assert Uri("https://example.com/?a=1&a=").query_params() == {"a": ["1", ""]}
    assert Uri("https://example.com/?flag").with_query({"b": 2}).query() == "flag=&b=2"

    # Fragments preserved across all mutators even when starting with empty query
    frag_base = Uri("https://example.com/docs#intro")
    assert frag_base.with_query({"page": 1}).value() == "https://example.com/docs?page=1#intro"
    assert (
        frag_base.with_query_if_missing({"lang": "en"}).value()
        == "https://example.com/docs?lang=en#intro"
    )
    assert frag_base.replace_query({"v": 2}).value() == "https://example.com/docs?v=2#intro"
    assert (
        frag_base.push_onto_query("tag", "py").value()
        == "https://example.com/docs?tag=py#intro"
    )
    assert frag_base.without_query("missing").value() == "https://example.com/docs#intro"

    # with_query_if_missing keeps existing empty strings and ignores None additions
    keep_empty = Uri("https://example.com/?name=&a=1").with_query_if_missing(
        {"name": "Ada", "a": None, "skip": None, "ok": False, "yes": True}
    )
    assert keep_empty.query_params() == {"name": "", "a": "1", "ok": "0", "yes": "1"}

    # Parameter ordering preserved cleanly
    ordered = Uri("https://example.com/?b=2&a=1").with_query({"a": 9, "c": 3})
    assert ordered.query() == "b=2&a=9&c=3"

    # Port validation rejects 0, negative, non-numeric, and > 65535
    for bad_port_uri in (
        "https://example.com:0/",
        "https://example.com:-1/",
        "https://example.com:abc/",
        "https://example.com:70000/",
    ):
        with pytest.raises(ValueError):
            Uri(bad_port_uri)

    # Paths are preserved verbatim without normalizing slashes, dot segments, or percent-encoding
    raw_path_uri = Uri("https://example.com/a//b/../c%20d/")
    assert raw_path_uri.path() == "/a//b/../c%20d/"
    assert raw_path_uri.path_segments() == ["a", "b", "..", "c%20d"]

    # Caller input mappings and sequences are never mutated
    caller_nested = {"nested": {"k": "v"}}
    caller_list = ["a", "b"]
    u_mut1 = Uri("https://example.com").with_query(caller_nested)
    u_mut2 = u_mut1.with_query_if_missing({"other": caller_list})
    u_mut3 = u_mut2.replace_query(caller_nested)
    _ = u_mut3.push_onto_query("tags", caller_list)
    assert caller_nested == {"nested": {"k": "v"}}
    assert caller_list == ["a", "b"]


def test_uri_empty_keys_conflicts_raw_equality_and_early_bounds() -> None:
    # Raw equality preserves URL case semantics while host()/scheme() normalize
    assert Uri("HTTP://Example.com/") != Uri("http://example.com/")

    # Empty keys ignored cleanly during parsing and subsequent query mutations
    empty_key = Uri("https://example.com/?=x&a=1")
    assert empty_key.query_params() == {"a": "1"}
    assert empty_key.with_query({"b": 2}).value() == "https://example.com/?a=1&b=2"

    # Conflicting scalar/list vs nested bracket query keys rejected cleanly in both orders
    for conflicting_uri in (
        "https://example.com/?a=1&a[b]=2",
        "https://example.com/?a[b]=2&a=1",
        "https://example.com/?a=1&a[]=x",
        "https://example.com/?a[]=x&a=1",
        "https://example.com/?a[b][c]=1&a[b]=2",
    ):
        with pytest.raises(ValueError, match="Conflicting query parameter"):
            Uri(conflicting_uri).query_params()

    # Duplicate explicit bracket index retains the last value cleanly
    assert Uri("https://example.com/?a[0]=x&a[0]=y").query_params() == {"a": ["y"]}

    # Length bound and early parse/encode field count bounds
    with pytest.raises(ValueError, match="maximum length"):
        Uri("https://example.com/?" + "a" * 33_000)

    many_within_len = "&".join(f"k{i}=v" for i in range(2_000))
    assert len(many_within_len) < 32_768
    with pytest.raises(ValueError, match="maximum"):
        Uri(f"https://example.com/?{many_within_len}").query_params()

    with pytest.raises(ValueError, match="maximum"):
        Uri("https://example.com").replace_query({f"k{i}": i for i in range(1_001)})
    with pytest.raises(ValueError, match="maximum"):
        Uri("https://example.com").replace_query({"items": list(range(1_001))})

    # Bracketed array-of-objects and nested list syntax round-trip cleanly without corruption
    arr_obj = Uri("https://example.com/?a[][b]=1&a[][b]=2")
    assert arr_obj.query_params() == {"a": [{"b": "1"}, {"b": "2"}]}
    mutated_arr_obj = arr_obj.with_query({"x": 1})
    assert mutated_arr_obj.query_params() == {"a": [{"b": "1"}, {"b": "2"}], "x": "1"}
    assert Uri("https://example.com/?a[][b][c]=1").query_params() == {"a": [{"b": {"c": "1"}}]}
    assert Uri("https://example.com/?a[][]=1").query_params() == {"a": [["1"]]}
    assert Uri("https://example.com/?a[x][][y]=1").query_params() == {"a": {"x": [{"y": "1"}]}}

    # Empty nested dict keys rejected during encoding, and oversized encoded values fail early
    with pytest.raises(ValueError, match="nested key must not be empty"):
        Uri("https://example.com").with_query({"a": {"": "v"}})
    with pytest.raises(ValueError, match="maximum URI length"):
        Uri("https://example.com").with_query({"a": " " * 40_000})
    with pytest.raises(ValueError, match="maximum URI length"):
        Uri("https://example.com").replace_query({f"k{i}": "x" * 100 for i in range(400)})
