from __future__ import annotations

import asyncio
import importlib
import os
import subprocess
import sys
from abc import ABC, abstractmethod
from collections.abc import Awaitable, Callable, Iterator, Mapping
from dataclasses import dataclass
from pathlib import Path
from types import SimpleNamespace
from typing import Any, ClassVar

import pytest

import swiftpy as top_pkg
import swiftpy.helpers as helpers_pkg
from swiftpy import Application, Response, json_response
from swiftpy import __all__ as top_level_all
from swiftpy import app as top_level_app
from swiftpy import isset as top_level_isset
from swiftpy import request as top_level_request
from swiftpy import resolve as top_level_resolve
from swiftpy.core import container as container_module
from swiftpy.core.config import Config
from swiftpy.core.container import bind_container
from swiftpy.core.container_exceptions import (
    BindingNotFoundError,
    PrimitiveResolutionError,
    ResolutionError,
)
from swiftpy.core.context import Context
from swiftpy.database.orm.model import Model
from swiftpy.database.orm.relationships import HasOne
from swiftpy.helpers import __all__ as helpers_all
from swiftpy.helpers import app as helpers_app
from swiftpy.helpers import helper as helper_mod
from swiftpy.helpers import isset
from swiftpy.helpers import request as helpers_request
from swiftpy.helpers import resolve as helpers_resolve
from swiftpy.helpers.helper import __all__ as helper_all
from swiftpy.helpers.helper import app as helper_app
from swiftpy.helpers.helper import isset as helper_isset
from swiftpy.helpers.helper import request as helper_request
from swiftpy.helpers.helper import resolve as helper_resolve
from swiftpy.http.request import Request
from swiftpy.schemas import BaseSchema, Field
from swiftpy.testing.http_client import TestClient
from swiftpy.validation.form_request import FormRequest
from swiftpy.validation.validator import ValidatedData


@dataclass
class _Address:
    city: str
    zip_code: str | None = None
    _internal_code: str = "secret-code"


class _SlottedBox:
    __slots__ = ("_hidden_slot", "empty", "value")

    def __init__(self, value: Any, empty: Any = None) -> None:
        self.value = value
        self.empty = empty
        self._hidden_slot = "slot-secret"


class _CustomMapping(Mapping[str, Any]):
    def __init__(self, items: dict[str, Any]) -> None:
        self._items = items

    def __getitem__(self, key: str) -> Any:
        return self._items[key]

    def __iter__(self) -> Iterator[str]:
        return iter(self._items)

    def __len__(self) -> int:
        return len(self._items)


class _PropertyHolder:
    def __init__(self, first: str) -> None:
        self.first = first

    @property
    def label(self) -> str:
        return f"user:{self.first}"

    def compute(self) -> str:
        return self.first


class _ProfileModel(Model):
    __table__ = "isset_profiles"
    id: int
    bio: str | None = None
    __guarded__: ClassVar[list[str]] = []


class _UserModel(Model):
    __table__ = "isset_users"
    __prevent_lazy_loading__: ClassVar[bool] = True

    id: int
    name: str
    age: int = 0
    nickname: str | None = None
    profile = HasOne("_ProfileModel", foreign_key="user_id")
    __guarded__: ClassVar[list[str]] = []


class _SampleFormRequest(FormRequest):
    def rules(self) -> dict[str, Any]:
        return {"email": "required|email"}


def _make_request(
    *,
    method: str = "POST",
    query_string: bytes = b"",
    headers: list[tuple[bytes, bytes]] | None = None,
    body: bytes = b"",
) -> Request:
    scope: dict[str, Any] = {
        "type": "http",
        "method": method,
        "path": "/test",
        "query_string": query_string,
        "headers": headers or [],
    }
    sent = False

    async def receive() -> dict[str, Any]:
        nonlocal sent
        if not sent:
            sent = True
            return {"type": "http.request", "body": body, "more_body": False}
        return {"type": "http.request", "body": b"", "more_body": False}

    return Request(scope, receive)


def test_isset_exports_and_scalar_checks() -> None:
    assert isset is helper_isset
    assert isset is top_level_isset

    assert isset(None) is False
    assert isset(0) is True
    assert isset(False) is True
    assert isset("") is True
    assert isset([]) is True
    assert isset({}) is True


def test_isset_dict_dot_notation_literal_and_multikey() -> None:
    payload: dict[str, Any] = {
        "name": "Alice",
        "empty_str": "",
        "zero": 0,
        "flag": False,
        "empty_list": [],
        "null_val": None,
        "user.name": "literal-dotted",
        "shadowed.none": None,
        "shadowed": {"none": "nested"},
        "user": {
            "profile": {
                "email": "alice@example.com",
                "bio": None,
            },
            "roles": ["admin", {"scope": "write"}, None],
        },
        "none_branch": None,
    }

    assert isset(payload, "name") is True
    assert isset(payload, "empty_str") is True
    assert isset(payload, "zero") is True
    assert isset(payload, "flag") is True
    assert isset(payload, "empty_list") is True
    assert isset(payload, "null_val") is False
    assert isset(payload, "missing") is False

    # Nested dot-notation
    assert isset(payload, "user.profile.email") is True
    assert isset(payload, "user.profile.bio") is False
    assert isset(payload, "user.roles.0") is True
    assert isset(payload, "user.roles.1.scope") is True
    assert isset(payload, "user.roles.2") is False
    assert isset(payload, "user.roles.9") is False
    assert isset(payload, "none_branch.anything") is False

    # Literal key takes precedence over dot traversal
    assert isset(payload, "user.name") is True
    assert isset(payload, "shadowed.none") is False

    # Malformed dot paths and unhashable keys never crash
    assert isset(payload, "") is False
    assert isset(payload, ".name") is False
    assert isset(payload, "user.") is False
    assert isset(payload, "user..profile") is False
    assert isset(payload, ["unhashable"]) is False

    # Multiple variadic keys require every key to exist and be non-None
    assert isset(payload, "name", "zero", "user.profile.email") is True
    assert isset(payload, "name", "null_val") is False
    assert isset(payload, "name", "missing") is False
    assert isset(None, "name") is False


def test_isset_sequences_sets_and_primitives() -> None:
    items = ["first", None, 0, {"k": "v"}]
    assert isset(items, 0) is True
    assert isset(items, 1) is False
    assert isset(items, 2) is True
    assert isset(items, -1) is True
    assert isset(items, -3) is False
    assert isset(items, 99) is False
    assert isset(items, "3.k") is True
    assert isset(items, True) is False  # bool is not a sequence index

    tags = {"swift", "py", 0, None}
    assert isset(tags, "swift") is True
    assert isset(tags, 0) is True
    assert isset(tags, "missing") is False
    assert isset(tags, None) is False
    assert isset(frozenset({"a"}), "a") is True

    # Primitives do not expose string/int built-in methods as keys
    assert isset("hello", "upper") is False
    assert isset("hello", 0) is False
    assert isset(42, "real") is False
    assert isset({"n": 42}, "n.bit_length") is False


def test_isset_objects_dataclasses_slots_and_properties() -> None:
    addr = _Address(city="Lagos", zip_code=None)
    holder = SimpleNamespace(
        profile=addr,
        count=0,
        absent=None,
        _private_token="top-secret",
    )
    assert isset(holder, "profile.city") is True
    assert isset(holder, "profile.zip_code") is False
    assert isset(holder, "count") is True
    assert isset(holder, "absent") is False
    assert isset(holder, "missing") is False
    # Underscore-prefixed attributes on objects/dataclasses must be blocked
    assert isset(holder, "_private_token") is False
    assert isset(holder, "profile._internal_code") is False
    assert isset(addr, "_internal_code") is False

    slotted = _SlottedBox(value="ok", empty=None)
    assert isset(slotted, "value") is True
    assert isset(slotted, "empty") is False
    assert isset(slotted, "other") is False
    assert isset(slotted, "_hidden_slot") is False

    prop_obj = _PropertyHolder("ada")
    assert isset(prop_obj, "first") is True
    assert isset(prop_obj, "label") is True
    assert isset(prop_obj, "compute") is False
    assert isset(prop_obj, "__class__") is False

    # Underscore-prefixed keys in dicts and Mapping implementations must be preserved
    raw_map = {"_token": "csrf-123", "__meta": {"_id": 42, "_empty": None}}
    assert isset(raw_map, "_token") is True
    assert isset(raw_map, "__meta._id") is True
    assert isset(raw_map, "__meta._empty") is False

    custom_map = _CustomMapping({"_api_key": "k-1", "public": "ok", "_null": None})
    assert isset(custom_map, "_api_key", "public") is True
    assert isset(custom_map, "_null") is False


async def test_isset_with_framework_types(tmp_path: Path) -> None:
    # ValidatedData
    validated = ValidatedData({"user": ValidatedData({"email": "a@b.com", "bio": None})})
    assert isset(validated, "user.email") is True
    assert isset(validated, "user.bio") is False

    # Config
    cfg_dir = tmp_path / "cfg"
    cfg_dir.mkdir()
    (cfg_dir / "app.py").write_text(
        'CONFIG = {"name": "Swift", "nullable": None, "nested": {"ok": False}}\n',
        encoding="utf-8",
    )
    cfg = Config.load(cfg_dir)
    assert isset(cfg, "app.name") is True
    assert isset(cfg, "app.nested.ok") is True
    assert isset(cfg, "app.nullable") is False
    assert isset(cfg, "app.missing") is False

    # Request (query, JSON body, headers)
    json_req = _make_request(
        query_string=b"page=2",
        headers=[(b"content-type", b"application/json")],
        body=b'{"user": {"name": "Ada", "opt": null}}',
    )
    assert isset(json_req, "page") is True
    assert isset(json_req, "user.name") is False  # JSON not loaded yet
    await json_req.input()
    assert isset(json_req, "page", "user.name") is True
    assert isset(json_req, "user.opt") is False
    assert isset(json_req.headers, "Content-Type") is True
    assert isset(json_req.headers, "X-Missing") is False

    # FormData & multipart Request (parsed through real MultipartParser)
    boundary = "----SwiftPYHelperBoundary"
    multipart_body = (
        f"--{boundary}\r\n"
        'Content-Disposition: form-data; name="title"\r\n\r\n'
        "Hello\r\n"
        f"--{boundary}\r\n"
        'Content-Disposition: form-data; name="avatar"; filename="avatar.png"\r\n'
        "Content-Type: image/png\r\n\r\n"
        "png-data\r\n"
        f"--{boundary}--\r\n"
    ).encode()
    multipart_req = _make_request(
        headers=[
            (b"content-type", f"multipart/form-data; boundary={boundary}".encode())
        ],
        body=multipart_body,
    )
    form = await multipart_req.form()
    assert isset(form, "title") is True
    assert isset(form, "avatar") is True
    assert isset(form, "missing") is False

    assert isset(multipart_req, "title") is True
    assert isset(multipart_req, "avatar") is True
    assert isset(multipart_req, "avatar.filename") is True

    # FormRequest (raw_data before validation, data after validation)
    raw_fr = _SampleFormRequest(raw_data={"email": "raw@example.com"}, request=multipart_req)
    assert isset(raw_fr, "email") is True
    assert isset(raw_fr, "missing") is False
    # Internal FormRequest attributes must not be treated as form input keys
    assert isset(raw_fr, "request") is False
    assert isset(raw_fr, "raw_data") is False
    assert isset(raw_fr, "data") is False
    assert isset(raw_fr, "validation_result") is False
    assert isset(raw_fr, "request.path") is False

    validated_fr = _SampleFormRequest(
        data=ValidatedData({"email": "valid@example.com", "extra": None}),
        raw_data={"email": "raw@example.com", "stripped": "ignored"},
        request=multipart_req,
    )
    assert isset(validated_fr, "email") is True
    assert isset(validated_fr, "extra") is False
    assert isset(validated_fr, "stripped") is False
    assert isset(validated_fr, "request") is False
    assert isset(validated_fr, "raw_data") is False

    # If the form data itself contains 'request' or 'raw_data' keys, isset() returns True
    fr_with_named_inputs = _SampleFormRequest(
        data=ValidatedData({"request": "user-request-field", "raw_data": {"nested": 1}}),
        request=multipart_req,
    )
    assert isset(fr_with_named_inputs, "request") is True
    assert isset(fr_with_named_inputs, "raw_data.nested") is True
    await multipart_req.close()

    # Model: columns + loaded vs unloaded relations without triggering lazy-load error
    user = _UserModel(id=1, name="Alice", age=0, nickname=None)
    assert isset(user, "name", "age") is True
    assert isset(user, "nickname") is False
    assert isset(user, "unknown") is False
    assert isset(user, "profile") is False  # Unloaded relation must NOT raise
    # Underscore-prefixed Model internals must be blocked
    assert isset(user, "_original") is False
    assert isset(user, "_exists") is False
    assert isset(user, "_loaded_relations") is False
    assert isset(user, "_init_keys") is False
    assert isset(user, "_modified_keys") is False
    assert isset(user, "__table__") is False
    assert isset({"user": user}, "user._original") is False
    assert isset({"user": user}, "user.name") is True

    user._loaded_relations["profile"] = _ProfileModel(id=9, bio="Backend dev")
    assert isset(user, "profile") is True
    assert isset(user, "profile.bio") is True
    assert isset(user, "profile._original") is False
    assert isset(user, "profile._exists") is False

    user._loaded_relations["profile"] = None
    assert isset(user, "profile") is False

    # Callable references typing check usage cleanly
    fn: Callable[[], Awaitable[None]] | None = None
    assert isset({"cb": fn}, "cb") is False

    # BaseSchema: canonical fields, aliases, nested schemas, and extra="allow" safety
    class _NestedMeta(BaseSchema):
        extra = "allow"
        region: str

    class _ItemSchema(BaseSchema):
        item_name: str = Field(..., alias="itemName")
        notes: str | None = None
        meta: _NestedMeta

    item = _ItemSchema.validate(
        {
            "itemName": "Feed",
            "meta": {"region": "north", "to_dict": "safe-extra"},
        }
    )
    assert isset(item, "item_name") is True
    assert isset(item, "itemName") is True
    assert isset(item, "notes") is False
    assert isset(item, "meta.region") is True
    assert isset(item, "meta.to_dict") is True
    assert isset(item, "__fields_set__") is False


class _GreetingService:
    def hello(self) -> str:
        return "hi"


class _RepoInterface:
    def __init__(self, endpoint: str) -> None:
        raise NotImplementedError

    def source(self) -> str:
        raise NotImplementedError


class _AbstractRepo(ABC):
    @abstractmethod
    def source(self) -> str: ...


class _MemoryRepo(_RepoInterface):
    def __init__(self) -> None:
        pass

    def source(self) -> str:
        return "memory"


class _MemoryAbcRepo(_AbstractRepo):
    def source(self) -> str:
        return "abc-memory"


class _SingletonCounter:
    pass


class _TransientItem:
    pass


def test_app_and_resolve_helpers(monkeypatch: pytest.MonkeyPatch) -> None:
    assert top_level_app is helper_app
    assert helpers_app is helper_app
    assert top_level_resolve is helper_resolve
    assert helpers_resolve is helper_resolve

    # 1. Unbootstrapped container raises RuntimeError without implicitly bootstrapping
    monkeypatch.setattr(container_module, "_container_fallback", None)
    token = container_module._container_var.set(None)
    try:
        with pytest.raises(RuntimeError, match="Application container not bootstrapped"):
            top_level_app()
        with pytest.raises(RuntimeError, match="Application container not bootstrapped"):
            top_level_app(_GreetingService)
        with pytest.raises(RuntimeError, match="Application container not bootstrapped"):
            top_level_resolve(_GreetingService)
        assert container_module._container_fallback is None
    finally:
        container_module._container_var.reset(token)

    # 2. Container lifetimes, interface bindings, and resolution errors
    application = Application(
        auto_discover_providers=False,
        config={"app": {"name": "AppOne"}},
    )
    assert top_level_app() is application.container
    resolved_from_app = top_level_app(_GreetingService)
    resolved_from_resolve = top_level_resolve(_GreetingService)
    assert isinstance(resolved_from_app, _GreetingService)
    assert isinstance(resolved_from_resolve, _GreetingService)
    assert resolved_from_app.hello() == "hi"

    abstract_target: type[Any] = _AbstractRepo
    application.container.singleton(_SingletonCounter)
    application.container.bind(_TransientItem)
    application.container.bind(_RepoInterface, _MemoryRepo)
    application.container.bind(abstract_target, _MemoryAbcRepo)

    s1 = top_level_app(_SingletonCounter)
    s2 = top_level_resolve(_SingletonCounter)
    assert s1 is s2

    t1 = top_level_app(_TransientItem)
    t2 = top_level_resolve(_TransientItem)
    assert t1 is not t2

    repo_app = top_level_app(_RepoInterface)
    repo_res = top_level_resolve(_RepoInterface)
    assert isinstance(repo_app, _MemoryRepo)
    assert isinstance(repo_res, _MemoryRepo)
    assert repo_app.source() == "memory"

    abc_app = top_level_app(abstract_target)
    abc_res = top_level_resolve(_AbstractRepo)
    assert isinstance(abc_app, _MemoryAbcRepo)
    assert isinstance(abc_res, _MemoryAbcRepo)
    assert abc_app.source() == "abc-memory"

    with pytest.raises(PrimitiveResolutionError):
        top_level_app(int)
    with pytest.raises(PrimitiveResolutionError):
        top_level_resolve(str)

    # 3. Multi-application container/config isolation via bind_container
    app_two = Application(
        auto_discover_providers=False,
        config={"app": {"name": "AppTwo"}},
    )
    # Unbound dependencies in app_two raise expected container resolution errors
    unbound_token: Any = "unbound.service.token"
    with pytest.raises(ResolutionError):
        top_level_app(_RepoInterface)
    with pytest.raises(TypeError):
        top_level_app(abstract_target)
    with pytest.raises(TypeError):
        top_level_resolve(_AbstractRepo)
    with pytest.raises(BindingNotFoundError):
        top_level_app(unbound_token)
    with pytest.raises(BindingNotFoundError):
        top_level_resolve(unbound_token)

    with bind_container(application.container):
        assert top_level_app() is application.container
        assert top_level_app(Config).get("app.name") == "AppOne"
        assert isinstance(top_level_app(_RepoInterface), _MemoryRepo)
        assert isinstance(top_level_app(abstract_target), _MemoryAbcRepo)
        # Direct ABC resolution via app() and resolve() works without type workarounds
        direct_abc_app = top_level_app(_AbstractRepo)
        assert isinstance(direct_abc_app, _MemoryAbcRepo)

    with bind_container(app_two.container):
        assert top_level_app() is app_two.container
        assert top_level_app(Config).get("app.name") == "AppTwo"
        with pytest.raises(ResolutionError):
            top_level_app(_RepoInterface)
        with pytest.raises(TypeError):
            top_level_app(_AbstractRepo)
        with pytest.raises(BindingNotFoundError):
            top_level_app(unbound_token)


@pytest.mark.asyncio
async def test_request_helper_in_and_out_of_request_context() -> None:
    assert top_level_request is helper_request
    assert helpers_request is helper_request

    Context.clear()
    with pytest.raises(RuntimeError, match="No active HTTP request"):
        top_level_request()
    with pytest.raises(RuntimeError, match="No active HTTP request"):
        top_level_request("key")

    application = Application(auto_discover_providers=False)

    @application.post("/echo")
    async def echo(req: Request) -> Response:
        assert top_level_request() is req
        bad_key: Any = 123
        with pytest.raises(TypeError):
            top_level_request(bad_key)
        await asyncio.sleep(0)
        return json_response(
            {
                "name": top_level_request("name"),
                "nullable_is_none": top_level_request("nullable", "fallback") is None,
                "role": top_level_request("role", "guest"),
                "page": top_level_request("page"),
            }
        )

    @application.post("/echo-no-req-param")
    async def echo_no_req_param() -> Response:
        assert top_level_request(None) is top_level_request()
        return json_response(
            {
                "name": top_level_request("name"),
                "page": top_level_request("page"),
                "role": top_level_request("role", "guest"),
            }
        )

    client = TestClient(application)
    res = await client.post("/echo?page=2", json={"name": "Ada", "nullable": None})
    res.assert_ok()
    res.assert_json(
        {
            "name": "Ada",
            "nullable_is_none": True,
            "role": "guest",
            "page": "2",
        }
    )

    # Handlers omitting Request parameter still preload JSON and form bodies for request(key)
    res_no_req_json = await client.post("/echo-no-req-param?page=5", json={"name": "Grace"})
    res_no_req_json.assert_ok()
    res_no_req_json.assert_json({"name": "Grace", "page": "5", "role": "guest"})

    res_no_req_form = await client.post(
        "/echo-no-req-param?page=6",
        data={"name": "Linus"},
    )
    res_no_req_form.assert_ok()
    res_no_req_form.assert_json({"name": "Linus", "page": "6", "role": "guest"})

    # Concurrent requests do not leak request() state across tasks
    concurrent_results = await asyncio.gather(
        *(
            client.post(
                f"/echo?page={idx}",
                json={"name": f"user-{idx}", "nullable": None},
            )
            for idx in range(20)
        )
    )
    for idx, resp in enumerate(concurrent_results):
        resp.assert_ok()
        resp.assert_json(
            {
                "name": f"user-{idx}",
                "nullable_is_none": True,
                "role": "guest",
                "page": str(idx),
            }
        )
    assert Context.get("request") is None


def test_v045_helper_export_parity_and_submodules() -> None:
    expected_new = {
        "DecryptException",
        "DumpAndDie",
        "UrlGenerationError",
        "abort_if",
        "abort_unless",
        "action",
        "app_path",
        "asset",
        "atap",
        "base_path",
        "blank",
        "config_path",
        "database_path",
        "dd",
        "decrypt",
        "dump",
        "encrypt",
        "filled",
        "literal",
        "now",
        "once",
        "redirect",
        "request",
        "retry",
        "secure_asset",
        "secure_url",
        "storage_path",
        "tap",
        "throw_if",
        "throw_unless",
        "to_action",
        "today",
    }
    assert expected_new.issubset(set(top_level_all))
    assert expected_new.issubset(set(helpers_all))
    assert expected_new.issubset(set(helper_all))
    assert set(helpers_all) == set(helper_all)

    for name in expected_new:
        assert getattr(top_pkg, name) is getattr(helpers_pkg, name)
        assert getattr(helpers_pkg, name) is getattr(helper_mod, name)


def test_v046_helper_export_parity_and_import_cycles() -> None:
    expected_v046 = {
        "Benchmark",
        "DeferredCallback",
        "Sleep",
        "SleepFake",
        "Timebox",
        "Uri",
        "View",
        "ViewEngine",
        "ViewError",
        "ViewNotFoundError",
        "atransform",
        "defer",
        "deferred_scope",
        "transform",
        "validator",
        "view",
    }
    assert expected_v046.issubset(set(top_level_all))
    assert expected_v046.issubset(set(helpers_all))
    assert expected_v046.issubset(set(helper_all))
    assert set(helpers_all) == set(helper_all)

    for name in expected_v046:
        assert getattr(top_pkg, name) is getattr(helpers_pkg, name)
        assert getattr(helpers_pkg, name) is getattr(helper_mod, name)

    for snippet in (
        "import swiftpy.support; import swiftpy.views; import swiftpy.core.application; import swiftpy.helpers.helper",
        "import swiftpy.core.application; import swiftpy.helpers.helper; import swiftpy.support; import swiftpy.views",
        "import swiftpy.validation; import swiftpy.mail; import swiftpy.queue.worker; from swiftpy import Uri, Sleep, Timebox, Benchmark, defer, transform, validator, view",
    ):
        res = subprocess.run(
            [sys.executable, "-c", snippet],
            cwd=os.getcwd(),
            check=True,
            capture_output=True,
            text=True,
        )
        assert res.returncode == 0


def test_v047_http_client_export_parity_and_import_cycles() -> None:
    http_client_pkg = importlib.import_module("swiftpy.http.client")
    expected_v047 = {
        "BatchInProgressException",
        "ConnectionException",
        "FakeSequence",
        "Http",
        "HttpBatch",
        "HttpClientException",
        "HttpClientManager",
        "HttpFake",
        "HttpPool",
        "HttpRequest",
        "HttpResponse",
        "PendingRequest",
        "RequestException",
    }
    assert expected_v047.issubset(set(top_level_all))
    assert expected_v047.issubset(set(http_client_pkg.__all__))

    for name in expected_v047:
        assert getattr(top_pkg, name) is getattr(http_client_pkg, name)

    for snippet in (
        "import swiftpy.http.client; import swiftpy.core.application; import swiftpy.helpers.helper; import swiftpy",
        "import swiftpy.core.application; import swiftpy.http.client; import swiftpy.support.defer; import swiftpy.support.sleep",
        "from swiftpy import Http, HttpBatch, HttpPool, HttpRequest, HttpResponse, PendingRequest, RequestException, ConnectionException, BatchInProgressException, HttpFake, FakeSequence",
    ):
        res = subprocess.run(
            [sys.executable, "-c", snippet],
            cwd=os.getcwd(),
            check=True,
            capture_output=True,
            text=True,
        )
        assert res.returncode == 0


def test_v048_images_export_parity_non_shadowing_and_import_cycles() -> None:
    images_pkg = importlib.import_module("swiftpy.images")
    expected_v048 = {
        "EncodedImageResult",
        "Image",
        "ImageDecodeError",
        "ImageDependencyError",
        "ImageDriver",
        "ImageException",
        "ImageFormatError",
        "ImageManager",
        "ImageOperationError",
        "ImageSecurityError",
        "ImageSourceError",
        "PillowImageDriver",
    }
    assert expected_v048.issubset(set(top_level_all))
    assert expected_v048.issubset(set(images_pkg.__all__))

    for name in expected_v048:
        assert getattr(top_pkg, name) is getattr(images_pkg, name)

    # Critical regression guard: `swiftpy.image` remains the validation rule factory
    validation_pkg = importlib.import_module("swiftpy.validation")
    assert top_pkg.image is validation_pkg.image

    for snippet in (
        "import swiftpy.images, swiftpy.filesystem, swiftpy.http.request, swiftpy.core.application, swiftpy; assert swiftpy.image.__module__ == 'swiftpy.validation.rules.file'",
        "import swiftpy.filesystem, swiftpy.images, swiftpy.http.request, swiftpy.core.application, swiftpy; assert swiftpy.image.__module__ == 'swiftpy.validation.rules.file'",
        "import swiftpy.http.request, swiftpy.filesystem.disk, swiftpy.images.image, swiftpy.core.application, swiftpy",
        "from swiftpy.images import Image; import swiftpy; assert swiftpy.image is swiftpy.validation.image",
    ):
        res = subprocess.run(
            [sys.executable, "-c", snippet],
            cwd=os.getcwd(),
            check=True,
            capture_output=True,
            text=True,
        )
        assert res.returncode == 0


def test_v049_packages_export_parity_and_import_cycles() -> None:
    expected_v049 = {
        "AboutCommand",
        "Command",
        "DiscoveredPackage",
        "PackageRegistry",
        "PackageTestCase",
        "TranslationError",
        "Translator",
        "ViewComponent",
        "atrans",
        "lang_path",
        "public_path",
        "resource_path",
        "trans",
        "views_path",
    }
    assert expected_v049.issubset(set(top_level_all))

    translation_pkg = importlib.import_module("swiftpy.translation")
    views_pkg = importlib.import_module("swiftpy.views")
    console_pkg = importlib.import_module("swiftpy.console")
    testing_pkg = importlib.import_module("swiftpy.testing")
    packages_mod = importlib.import_module("swiftpy.core.packages")

    assert top_pkg.AboutCommand is console_pkg.AboutCommand
    assert top_pkg.Command is console_pkg.Command
    assert top_pkg.DiscoveredPackage is packages_mod.DiscoveredPackage
    assert top_pkg.PackageRegistry is packages_mod.PackageRegistry
    assert top_pkg.PackageTestCase is testing_pkg.PackageTestCase
    assert top_pkg.TranslationError is translation_pkg.TranslationError
    assert top_pkg.Translator is translation_pkg.Translator
    assert top_pkg.atrans is translation_pkg.atrans
    assert top_pkg.trans is translation_pkg.trans
    assert top_pkg.ViewComponent is views_pkg.ViewComponent

    for name in ("TranslationError", "Translator", "atrans", "trans", "lang_path", "public_path", "resource_path", "views_path"):
        assert getattr(top_pkg, name) is getattr(helpers_pkg, name)
        assert getattr(helpers_pkg, name) is getattr(helper_mod, name)

    for snippet in (
        "import swiftpy.core.packages, swiftpy.core.providers.base, swiftpy.core.application, swiftpy.translation, swiftpy.views, swiftpy.console, swiftpy.testing, swiftpy",
        "import swiftpy.testing, swiftpy.console.cli, swiftpy.translation, swiftpy.views.components, swiftpy.core.application, swiftpy",
        "from swiftpy import AboutCommand, Command, PackageRegistry, PackageTestCase, Translator, ViewComponent, trans, lang_path, public_path, resource_path, views_path",
    ):
        res = subprocess.run(
            [sys.executable, "-c", snippet],
            cwd=os.getcwd(),
            check=True,
            capture_output=True,
            text=True,
        )
        assert res.returncode == 0


def test_v050_rate_limiter_export_parity_and_import_cycles() -> None:
    cache_pkg = importlib.import_module("swiftpy.cache")
    expected_cache_v050 = {"RateLimiter", "RateLimiterFake", "RateLimiterManager"}
    assert expected_cache_v050.issubset(set(top_level_all))
    assert expected_cache_v050.issubset(set(cache_pkg.__all__))
    for name in expected_cache_v050:
        assert getattr(top_pkg, name) is getattr(cache_pkg, name)

    assert "rate_limiter" in top_level_all
    assert "rate_limiter" in helpers_all
    assert "rate_limiter" in helper_all
    assert top_pkg.rate_limiter is helpers_pkg.rate_limiter
    assert helpers_pkg.rate_limiter is helper_mod.rate_limiter

    for snippet in (
        "import swiftpy.cache.rate_limiter, swiftpy.cache, swiftpy.core.application, swiftpy.helpers.helper, swiftpy",
        "import swiftpy.core.application, swiftpy.helpers.helper, swiftpy.cache.rate_limiter, swiftpy",
        "from swiftpy import RateLimiter, RateLimiterFake, RateLimiterManager, rate_limiter",
    ):
        res = subprocess.run(
            [sys.executable, "-c", snippet],
            cwd=os.getcwd(),
            check=True,
            capture_output=True,
            text=True,
        )
        assert res.returncode == 0


def test_v051_strings_export_parity_non_shadowing_and_import_cycles() -> None:
    support_pkg = importlib.import_module("swiftpy.support")
    strings_mod = importlib.import_module("swiftpy.support.strings")
    stringable_mod = importlib.import_module("swiftpy.support.stringable")
    html_mod = importlib.import_module("swiftpy.support.html")
    translation_pkg = importlib.import_module("swiftpy.translation")
    validation_pkg = importlib.import_module("swiftpy.validation")

    expected_support = {
        "HtmlString",
        "Str",
        "Stringable",
        "class_basename",
        "e",
        "pluralize",
        "re_replace_array",
        "singularize",
        "snake_case",
        "string",
    }
    expected_translation = {"__", "atrans_choice", "trans_choice"}
    expected_all = expected_support | expected_translation

    assert expected_all.issubset(set(top_level_all))
    assert expected_all.issubset(set(helpers_all))
    assert expected_all.issubset(set(helper_all))
    assert expected_support.issubset(set(support_pkg.__all__))
    assert expected_translation.issubset(set(translation_pkg.__all__))

    for name in expected_all:
        assert getattr(top_pkg, name) is getattr(helpers_pkg, name)
        assert getattr(helpers_pkg, name) is getattr(helper_mod, name)

    assert top_pkg.Str is strings_mod.Str is support_pkg.Str
    assert top_pkg.Stringable is stringable_mod.Stringable is support_pkg.Stringable
    assert top_pkg.HtmlString is html_mod.HtmlString is support_pkg.HtmlString
    assert top_pkg.e is html_mod.e is support_pkg.e
    assert top_pkg.__ is translation_pkg.__
    assert top_pkg.trans_choice is translation_pkg.trans_choice
    assert top_pkg.atrans_choice is translation_pkg.atrans_choice

    # Critical non-shadowing guard: `swiftpy.str_` stays the validation rule factory
    assert top_pkg.str_ is validation_pkg.str_

    for snippet in (
        "import swiftpy.support.strings, swiftpy.support.stringable, swiftpy.support.html, swiftpy.views, swiftpy.translation, swiftpy.database.orm.model, swiftpy",
        "import swiftpy.database.orm.model, swiftpy.views.engine, swiftpy.translation, swiftpy.support.strings, swiftpy; assert swiftpy.str_ is swiftpy.validation.str_",
        "from swiftpy import Str, Stringable, HtmlString, e, class_basename, re_replace_array, singularize, string, trans_choice, atrans_choice, __, str_; assert str_.__module__ == 'swiftpy.validation.rules.builtin'",
    ):
        res = subprocess.run(
            [sys.executable, "-c", snippet],
            cwd=os.getcwd(),
            check=True,
            capture_output=True,
            text=True,
        )
        assert res.returncode == 0
