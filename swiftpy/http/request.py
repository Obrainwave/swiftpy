from __future__ import annotations

import functools
import inspect
import json
import math
from collections.abc import (
    AsyncIterator,
    Callable,
    Generator,
    Iterator,
    Mapping,
    Sequence,
)
from typing import TYPE_CHECKING, Any, ClassVar, TypeVar, cast, overload
from urllib.parse import parse_qs, unquote

from swiftpy.core.config import Config
from swiftpy.core.container import get_container
from swiftpy.core.context import Context
from swiftpy.filesystem.exceptions import FileTooLargeError
from swiftpy.filesystem.uploads.handlers import FormData, MultipartParser
from swiftpy.filesystem.uploads.uploaded_file import UploadedFile
from swiftpy.http.client_ip import (
    TrustedProxies,
    extract_trusted_proxies_from_config,
    parse_trusted_proxies,
    resolve_client_ip,
)
from swiftpy.http.exceptions import (
    ClientDisconnect,
    HttpException,
    PayloadTooLargeError,
)
from swiftpy.images.image import Image
from swiftpy.support._str_ops import _wildcard_match
from swiftpy.validation.validator import ValidatedData
from swiftpy.validation.validator import validate as _validate_input

if TYPE_CHECKING:
    from swiftpy.schemas.base import BaseSchema
    from swiftpy.validation.rules.registry import RuleRegistry

_TargetSchemaT = TypeVar("_TargetSchemaT", bound="BaseSchema")


def _has_concrete_schema_marker(value: object) -> bool:
    return (
        isinstance(value, type)
        and getattr(value, "_is_swiftpy_schema", False) is True
        and any(
            getattr(b, "_is_swiftpy_schema", False) is True for b in value.__mro__[1:]
        )
    )

DEFAULT_MAX_BODY_SIZE: int = 2 * 1024 * 1024  # 2 MiB
DEFAULT_MAX_CONTENT_LENGTH: int = 2 * 1024 * 1024  # 2 MiB
DEFAULT_MAX_JSON_DEPTH: int = 32
_MAX_ACCEPT_HEADER_LENGTH: int = 4096
_MAX_PATH_PATTERN_LENGTH: int = 4096


def _parse_accept_header(raw_accept: str) -> list[tuple[str, float, int, int]]:
    """Parse an HTTP Accept header into entries sorted by RFC 9110 preference."""
    if not raw_accept or not raw_accept.strip():
        return []
    clipped = raw_accept[:_MAX_ACCEPT_HEADER_LENGTH]
    entries: list[tuple[str, float, int, int]] = []
    for idx, item in enumerate(clipped.split(",")):
        parts = item.strip().split(";")
        media_range = parts[0].strip().lower()
        if not media_range or "/" not in media_range or any(ch.isspace() for ch in media_range):
            continue
        type_part, subtype_part = media_range.split("/", 1)
        if not type_part or not subtype_part:
            continue

        q_val = 1.0
        extra_params = 0
        malformed_q = False
        for param in parts[1:]:
            stripped_param = param.strip()
            if not stripped_param or "=" not in stripped_param:
                continue
            p_key, _, p_val = stripped_param.partition("=")
            if p_key.strip().lower() == "q":
                try:
                    parsed_q = float(p_val.strip())
                except ValueError:
                    malformed_q = True
                    break
                if not math.isfinite(parsed_q) or parsed_q < 0.0 or parsed_q > 1.0:
                    malformed_q = True
                    break
                q_val = parsed_q
            else:
                extra_params += 1
        if malformed_q or q_val <= 0.0:
            continue

        if media_range == "*/*":
            specificity = 0
        elif subtype_part == "*":
            specificity = 1
        elif extra_params > 0:
            specificity = 3
        else:
            specificity = 2

        entries.append((media_range, q_val, specificity, idx))

    entries.sort(key=lambda entry: (-entry[1], -entry[2], entry[3]))
    return entries


def _is_json_media_type(media_type: str) -> bool:
    return media_type == "application/json" or media_type.endswith(("/json", "+json"))


def _is_html_media_type(media_type: str) -> bool:
    return media_type in {"text/html", "application/xhtml+xml"}


def _validate_json_depth(
    obj: Any,
    current_depth: int = 1,
    max_depth: int = DEFAULT_MAX_JSON_DEPTH,
) -> None:
    """Validate iteratively that nested JSON structures do not exceed maximum nesting depth."""
    stack: list[tuple[Any, int]] = [(obj, current_depth)]
    while stack:
        node, depth = stack.pop()
        if depth > max_depth:
            raise HttpException(
                f"JSON payload exceeds maximum allowed depth of {max_depth}",
                status_code=400,
            )
        if isinstance(node, dict):
            next_depth = depth + 1
            for val in node.values():
                if isinstance(val, (dict, list)):
                    stack.append((val, next_depth))
        elif isinstance(node, list):
            next_depth = depth + 1
            for item in node:
                if isinstance(item, (dict, list)):
                    stack.append((item, next_depth))


class RequestHeaders(Mapping[str, str]):
    """
    Case-insensitive, immutable HTTP request header container decoded as latin-1 per ASGI spec.
    Preserves duplicate headers via `.getlist(name)` while using last-wins semantics for
    dict-style single-value lookups (`headers[name]`, `headers.get(name)`).
    """

    __slots__ = ("_by_lower", "_items", "_list_by_lower")

    def __init__(self, raw_headers: list[tuple[bytes, bytes]] | None = None) -> None:
        items: list[tuple[str, str]] = []
        by_lower: dict[str, str] = {}
        list_by_lower: dict[str, list[str]] = {}

        for raw_k, raw_v in raw_headers or ():
            key = raw_k.decode("latin-1")
            val = raw_v.decode("latin-1")
            lower_key = key.lower()
            items.append((key, val))
            by_lower[lower_key] = val
            list_by_lower.setdefault(lower_key, []).append(val)

        self._items: list[tuple[str, str]] = items
        self._by_lower: dict[str, str] = by_lower
        self._list_by_lower: dict[str, list[str]] = list_by_lower

    def __getitem__(self, name: str) -> str:
        lower = name.lower()
        if lower not in self._by_lower:
            raise KeyError(name)
        return self._by_lower[lower]

    def __iter__(self) -> Iterator[str]:
        return iter(self._by_lower)

    def __len__(self) -> int:
        return len(self._by_lower)

    def __contains__(self, name: object) -> bool:
        if not isinstance(name, str):
            return False
        return name.lower() in self._by_lower

    def getlist(self, name: str) -> list[str]:
        """Return all values for `name` (case-insensitive) in arrival order."""
        return list(self._list_by_lower.get(name.lower(), ()))

    def raw_items(self) -> list[tuple[str, str]]:
        """Return all `(name, value)` header pairs in arrival order."""
        return list(self._items)


def _parse_cookie_headers(cookie_headers: list[str]) -> dict[str, str]:
    """Parse HTTP Cookie header strings into a decoded name -> value mapping."""
    cookies: dict[str, str] = {}
    for header in cookie_headers:
        for chunk in header.split(";"):
            part = chunk.strip()
            if not part or "=" not in part:
                continue
            name, value = part.split("=", 1)
            clean_name = name.strip()
            if not clean_name:
                continue
            clean_value = value.strip()
            if (
                len(clean_value) >= 2
                and clean_value[0] == '"'
                and clean_value[-1] == '"'
            ):
                clean_value = clean_value[1:-1]
            cookies[clean_name] = unquote(clean_value)
    return cookies


class _HasFileResult:
    """Boolean result for ``Request.has_file()`` supporting sync truthiness and ``await``."""

    __slots__ = ("_name", "_request")
    _is_has_file_result: ClassVar[bool] = True

    def __init__(self, request: Request, name: str) -> None:
        self._request = request
        self._name = name

    def __bool__(self) -> bool:
        return self._request._check_has_file_sync(self._name)

    async def _resolve(self) -> bool:
        if self._request._form is None and not self._request._input_loaded:
            media_type = (
                self._request.headers.get("content-type", "")
                .split(";", 1)[0]
                .strip()
                .lower()
            )
            if media_type == "multipart/form-data":
                await self._request.form()
        return bool(self)

    def __await__(self) -> Generator[Any, None, bool]:
        return self._resolve().__await__()

    def __eq__(self, other: object) -> bool:
        if isinstance(other, bool):
            return bool(self) is other
        if isinstance(other, _HasFileResult):
            return self._request is other._request and self._name == other._name
        return NotImplemented

    def __repr__(self) -> str:
        return f"_HasFileResult({bool(self)!r})"


class _ClientIPMethod:
    """Descriptor supporting both ``request.ip()`` and ``Request.ip()`` via one resolver path."""

    def __init__(self, func: Callable[[Request], str | None]) -> None:
        self._func = func
        self.__doc__ = func.__doc__
        self.__name__ = func.__name__
        self.__qualname__ = func.__qualname__

    def __get__(
        self,
        instance: Request | None,
        owner: type[Request] | None = None,
    ) -> Callable[[], str | None]:
        func = self._func

        def _call() -> str | None:
            target = instance if instance is not None else Context.get("request")
            if isinstance(target, Request):
                return func(target)
            return None

        functools.update_wrapper(_call, func)
        _call.__dict__.pop("__wrapped__", None)
        _call.__dict__["__signature__"] = inspect.Signature(
            return_annotation=str | None
        )
        if instance is not None:
            # Non-data descriptor: later ``request.ip`` lookups hit the instance dict directly.
            instance.__dict__[self.__name__] = _call
        return _call


class Request:
    _is_swiftpy_request: ClassVar[bool] = True
    _RESERVED_INPUT_ATTRS: ClassVar[frozenset[str]] = frozenset(
        {
            "admin_user",
            "asgi",
            "auth",
            "client",
            "cookies",
            "http_version",
            "ip",
            "is_admin",
            "is_authenticated",
            "path_params",
            "root_path",
            "route",
            "server",
            "session",
            "user",
            "validate",
        }
    )

    def __init__(
        self,
        scope: dict[str, Any],
        receive: Any,
        *,
        max_body_size: int = DEFAULT_MAX_BODY_SIZE,
        max_content_length: int | None = None,
        max_json_depth: int = DEFAULT_MAX_JSON_DEPTH,
        config: Config | None = None,
        trusted_proxies: Sequence[str] | TrustedProxies | str | None = None,
    ) -> None:
        self.scope = scope
        self._receive = receive
        self.max_body_size = max_body_size
        self.max_content_length = max_content_length
        self.max_json_depth = max_json_depth
        self._config = config
        self._explicit_trusted_proxies: TrustedProxies | None = (
            parse_trusted_proxies(trusted_proxies)
            if trusted_proxies is not None
            else None
        )
        self._client_ip_resolved: bool = False
        self._client_ip: str | None = None

        self._headers: RequestHeaders | None = None
        self._cached_accept_entries: list[tuple[str, float, int, int]] | None = None
        self._cookies: dict[str, str] | None = None
        self._query_params: dict[str, str] | None = None
        self._query_param_list: dict[str, list[str]] | None = None
        self._body: bytes | None = None
        self._json: Any = None
        self._json_parsed: bool = False
        self._form: FormData | None = None
        self._input_loaded: bool = False
        self._input_cache: dict[str, Any] = {}
        self._non_dict_payload: bool = False

        self.path_params: dict[str, Any] = {}
        self.state: dict[str, Any] = {}

    def _resolve_trusted_proxies(self) -> TrustedProxies:
        if self._explicit_trusted_proxies is not None:
            return self._explicit_trusted_proxies
        if self._config is not None:
            return extract_trusted_proxies_from_config(self._config)
        try:
            container = get_container()
            if container.has(Config):
                return extract_trusted_proxies_from_config(container.resolve(Config))
        except RuntimeError:
            pass
        return ()

    @_ClientIPMethod
    def ip(self) -> str | None:
        """
        Resolve the canonical client IPv4 or IPv6 address for this request
        (or active request in task Context when called via ``Request.ip()``).
        """
        if not self._client_ip_resolved:
            self._client_ip = resolve_client_ip(
                self.scope,
                self.headers,
                trusted_proxies=self._resolve_trusted_proxies(),
            )
            self._client_ip_resolved = True
        return self._client_ip

    @property
    def method(self) -> str:
        return cast(str, self.scope["method"])

    @property
    def path(self) -> str:
        return cast(str, self.scope["path"])

    @property
    def scheme(self) -> str:
        raw_scheme = self.scope.get("scheme")
        if isinstance(raw_scheme, str) and raw_scheme:
            return raw_scheme
        return "http"

    @property
    def headers(self) -> RequestHeaders:
        if self._headers is None:
            self._headers = RequestHeaders(self.scope.get("headers", []))
        return self._headers

    @property
    def cookies(self) -> dict[str, str]:
        """Parsed dictionary of HTTP request cookies decoded from Cookie headers."""
        if self._cookies is None:
            self._cookies = _parse_cookie_headers(self.headers.getlist("cookie"))
        return dict(self._cookies)

    def cookie(self, name: str, default: str | None = None) -> str | None:
        """Return the decoded value of the named HTTP cookie, or `default` if absent."""
        if self._cookies is None:
            self._cookies = _parse_cookie_headers(self.headers.getlist("cookie"))
        return self._cookies.get(name, default)

    @property
    def query_param_list(self) -> dict[str, list[str]]:
        """Parsed dictionary of URL query string parameters with all values as lists (cached)."""
        if self._query_param_list is None:
            raw_qs: bytes = self.scope.get("query_string", b"")
            if not raw_qs:
                self._query_param_list = {}
            else:
                decoded = raw_qs.decode("utf-8", errors="replace")
                self._query_param_list = parse_qs(
                    decoded,
                    keep_blank_values=True,
                    encoding="utf-8",
                    errors="replace",
                )
        return self._query_param_list

    @property
    def query_params(self) -> dict[str, str]:
        """Parsed dictionary of URL query string parameters (first value for each key, cached)."""
        if self._query_params is None:
            self._query_params = {
                k: v[0] for k, v in self.query_param_list.items() if v
            }
        return self._query_params

    async def body(self, *, max_size: int | None = None) -> bytes:
        limit = max_size if max_size is not None else self.max_body_size

        content_length_values = self.headers.getlist("content-length")
        if content_length_values:
            parsed_lengths: list[int] = []
            for raw_cl in content_length_values:
                try:
                    parsed_cl = int(raw_cl)
                except ValueError:
                    raise HttpException(
                        "Invalid Content-Length header", status_code=400
                    ) from None
                if parsed_cl < 0:
                    raise HttpException(
                        "Invalid Content-Length header", status_code=400
                    )
                parsed_lengths.append(parsed_cl)
            if len(content_length_values) > 1 and (
                len(set(parsed_lengths)) > 1
                or len({val.strip() for val in content_length_values}) > 1
            ):
                raise HttpException(
                    "Conflicting Content-Length headers", status_code=400
                )
            content_length = parsed_lengths[0]
            cl_limit = (
                self.max_content_length
                if self.max_content_length is not None
                else limit
            )
            if cl_limit is not None and content_length > cl_limit:
                raise PayloadTooLargeError(
                    f"Request content length exceeds maximum size of {cl_limit} bytes"
                )
            if limit is not None and content_length > limit:
                raise PayloadTooLargeError(
                    f"Request body exceeds maximum size of {limit} bytes"
                )

        if self._body is None:
            chunks: list[bytes] = []
            total_bytes = 0

            while True:
                message = await self._receive()
                msg_type = message.get("type")

                if msg_type == "http.disconnect":
                    raise ClientDisconnect(
                        "Client disconnected before request body was completely received"
                    )

                chunk: bytes = message.get("body", b"")
                total_bytes += len(chunk)
                if limit is not None and total_bytes > limit:
                    raise PayloadTooLargeError(
                        f"Request body exceeds maximum size of {limit} bytes"
                    )

                chunks.append(chunk)

                if not message.get("more_body", False):
                    break

            self._body = b"".join(chunks)
        elif limit is not None and len(self._body) > limit:
            raise PayloadTooLargeError(
                f"Request body exceeds maximum size of {limit} bytes"
            )

        return self._body

    async def json(self) -> Any:
        if not self._json_parsed:
            raw_bytes = await self.body()
            if not raw_bytes:
                empty_json: dict[str, Any] = {}
                self._json = empty_json
            else:
                try:
                    raw_text = raw_bytes.decode("utf-8")
                    self._json = json.loads(raw_text) if raw_text else {}
                except (
                    UnicodeDecodeError,
                    json.JSONDecodeError,
                    RecursionError,
                    ValueError,
                ):
                    raise HttpException(
                        "Invalid JSON payload", status_code=400
                    ) from None
                _validate_json_depth(self._json, max_depth=self.max_json_depth)
            self._json_parsed = True

        return self._json

    def _resolve_upload_limits(self) -> tuple[int, int, int, int, int, int, str | None]:
        """Resolve upload parser limits from filesystems.uploads config and Request overrides."""
        default_max_file = 100 * 1024 * 1024
        default_max_req = 200 * 1024 * 1024
        default_mem_limit = 1024 * 1024
        default_max_part_header = 16 * 1024
        default_max_parts = 1000

        uploads_cfg: Mapping[str, Any] | None = None
        try:
            container = get_container()
            if container.has(Config):
                cfg = container.resolve(Config)
                raw_cfg = cfg.get("filesystems.uploads")
                if isinstance(raw_cfg, Mapping):
                    uploads_cfg = raw_cfg
        except RuntimeError:
            uploads_cfg = None

        max_file_size = default_max_file
        memory_limit = default_mem_limit
        max_field_size = default_mem_limit
        max_part_header_size = default_max_part_header
        max_parts = default_max_parts
        temp_dir: str | None = None
        cfg_max_request: int | None = None

        if uploads_cfg is not None:
            raw_file_limit = uploads_cfg.get("max_file_size")
            if isinstance(raw_file_limit, int) and not isinstance(raw_file_limit, bool) and raw_file_limit > 0:
                max_file_size = raw_file_limit
            raw_mem = uploads_cfg.get("memory_limit")
            if isinstance(raw_mem, int) and not isinstance(raw_mem, bool) and raw_mem > 0:
                memory_limit = raw_mem
                max_field_size = memory_limit
            raw_field_limit = uploads_cfg.get("max_field_size")
            if isinstance(raw_field_limit, int) and not isinstance(raw_field_limit, bool) and raw_field_limit > 0:
                max_field_size = raw_field_limit
            raw_header_limit = uploads_cfg.get("max_part_header_size")
            if isinstance(raw_header_limit, int) and not isinstance(raw_header_limit, bool) and raw_header_limit > 0:
                max_part_header_size = raw_header_limit
            raw_parts_limit = uploads_cfg.get("max_parts")
            if isinstance(raw_parts_limit, int) and not isinstance(raw_parts_limit, bool) and raw_parts_limit > 0:
                max_parts = raw_parts_limit
            raw_req_limit = uploads_cfg.get("max_request_size")
            if isinstance(raw_req_limit, int) and not isinstance(raw_req_limit, bool) and raw_req_limit > 0:
                cfg_max_request = raw_req_limit
            raw_temp_dir = uploads_cfg.get("temp_dir")
            if isinstance(raw_temp_dir, str) and raw_temp_dir.strip():
                temp_dir = raw_temp_dir

        if self.max_body_size != DEFAULT_MAX_BODY_SIZE and self.max_body_size is not None:
            max_request_size = (
                min(self.max_body_size, cfg_max_request)
                if cfg_max_request is not None
                else self.max_body_size
            )
        elif cfg_max_request is not None:
            max_request_size = cfg_max_request
        else:
            max_request_size = (
                self.max_body_size if self.max_body_size is not None else default_max_req
            )

        return (
            max_file_size,
            max_request_size,
            memory_limit,
            max_field_size,
            max_part_header_size,
            max_parts,
            temp_dir,
        )

    def _validate_multipart_content_length(self, max_request_size: int) -> None:
        content_length_values = self.headers.getlist("content-length")
        if not content_length_values:
            return
        parsed_lengths: list[int] = []
        for raw_cl in content_length_values:
            try:
                parsed_cl = int(raw_cl)
            except ValueError:
                raise HttpException(
                    "Invalid Content-Length header", status_code=400
                ) from None
            if parsed_cl < 0:
                raise HttpException(
                    "Invalid Content-Length header", status_code=400
                )
            parsed_lengths.append(parsed_cl)
        if len(content_length_values) > 1 and (
            len(set(parsed_lengths)) > 1
            or len({val.strip() for val in content_length_values}) > 1
        ):
            raise HttpException(
                "Conflicting Content-Length headers", status_code=400
            )
        if parsed_lengths[0] > max_request_size:
            raise FileTooLargeError(
                f"Request payload exceeds maximum allowed size of {max_request_size} bytes."
            )

    async def form(self) -> FormData:
        if self._form is None:
            content_type = self.headers.get("content-type", "")
            if "multipart/form-data" in content_type.lower():
                boundary = MultipartParser.extract_boundary(content_type)
                (
                    max_file_size,
                    max_request_size,
                    memory_limit,
                    max_field_size,
                    max_part_header_size,
                    max_parts,
                    temp_dir,
                ) = self._resolve_upload_limits()
                self._validate_multipart_content_length(max_request_size)
                parser = MultipartParser(
                    boundary,
                    max_file_size=max_file_size,
                    max_request_size=max_request_size,
                    memory_limit=memory_limit,
                    max_field_size=max_field_size,
                    max_part_header_size=max_part_header_size,
                    max_parts=max_parts,
                    temp_dir=temp_dir,
                )
                if self._body is not None:
                    async def _body_stream(raw: bytes) -> AsyncIterator[bytes]:
                        chunk_size = 64 * 1024
                        for i in range(0, len(raw), chunk_size):
                            yield raw[i : i + chunk_size]

                    self._form = await parser.parse(_body_stream(self._body))
                else:
                    self._form = await parser.parse(self._receive)
            else:
                raw_bytes = await self.body()
                form_data = FormData()
                if raw_bytes:
                    decoded = raw_bytes.decode("utf-8", errors="replace")
                    parsed = parse_qs(decoded, keep_blank_values=True)
                    for k, vals in parsed.items():
                        for v in vals:
                            form_data.add_field(k, v)
                self._form = form_data
        return self._form

    async def file(self, name: str) -> UploadedFile | None:
        form_data = await self.form()
        return form_data.get_file(name)

    async def image(self, name: str) -> Image | None:
        """Retrieve an uploaded image field as an ``Image`` instance, or ``None`` if absent."""
        uploaded = await self.file(name)
        if uploaded is None:
            return None
        return Image.from_upload(uploaded)

    @overload
    async def files(self, name: str) -> list[UploadedFile]: ...

    @overload
    async def files(self, name: None = None) -> dict[str, list[UploadedFile]]: ...

    async def files(
        self, name: str | None = None
    ) -> list[UploadedFile] | dict[str, list[UploadedFile]]:
        form_data = await self.form()
        if name is not None:
            return form_data.get_files(name)
        return dict(form_data.files_list)

    def _check_has_file_sync(self, name: str) -> bool:
        if self._form is not None:
            return any(bool(uploaded.filename) for uploaded in self._form.get_files(name))
        if self._input_loaded:
            value = self._input_cache.get(name)
            if isinstance(value, UploadedFile):
                return bool(value.filename)
            if isinstance(value, list):
                return any(
                    isinstance(item, UploadedFile) and bool(item.filename)
                    for item in value
                )
        return False

    def has_file(self, name: str) -> _HasFileResult:
        """Return whether a non-empty uploaded file is present for `name` (sync or awaitable)."""
        return _HasFileResult(self, name)

    async def input(
        self,
        key: str | None = None,
        default: Any = None,
        *,
        _preload: bool = False,
    ) -> Any:
        """Load (and cache) merged query parameters and request body fields, or return one field."""
        if not self._input_loaded:
            merged: dict[str, Any] = dict(self.query_params)
            content_type = self.headers.get("content-type", "")
            media_type = content_type.split(";", 1)[0].strip().lower()

            if media_type in (
                "application/x-www-form-urlencoded",
                "multipart/form-data",
            ):
                try:
                    form_data = await self.form()
                except (HttpException, ValueError) as exc:
                    if isinstance(exc, (PayloadTooLargeError, ClientDisconnect)) or not _preload:
                        raise
                    if key is not None:
                        return merged.get(key, default)
                    return dict(merged)
                for k, vals in form_data.fields_list.items():
                    merged[k] = vals[0] if len(vals) == 1 else list(vals)
                for k, flist in form_data.files_list.items():
                    if k not in form_data.fields_list:
                        merged[k] = flist[0] if len(flist) == 1 else list(flist)
                for k in form_data.empty_file_fields:
                    if k not in form_data.fields_list and k not in form_data.files_list:
                        merged.pop(k, None)
            elif (
                media_type == "application/json"
                or media_type.endswith("+json")
                or not media_type
            ):
                raw_bytes = await self.body()
                if raw_bytes.strip():
                    try:
                        parsed = await self.json()
                    except (HttpException, ValueError) as exc:
                        if isinstance(exc, (PayloadTooLargeError, ClientDisconnect)) or not _preload:
                            raise
                        if key is not None:
                            return merged.get(key, default)
                        return dict(merged)
                    if isinstance(parsed, dict):
                        merged.update(parsed)
                    else:
                        self._non_dict_payload = True

            self._input_cache = merged
            self._input_loaded = True

        if key is not None:
            return self._input_cache.get(key, default)
        return dict(self._input_cache)

    def _current_input_mapping(self) -> dict[str, Any]:
        return self._input_cache if self._input_loaded else self.query_params

    def all(self) -> dict[str, Any]:
        """Return all loaded input parameters (or query parameters if body has not been loaded)."""
        return dict(self._current_input_mapping())

    def get(self, key: str, default: Any = None) -> Any:
        """Return an input parameter by key, or `default` when absent."""
        return self._current_input_mapping().get(key, default)

    def has(self, key: str) -> bool:
        """Return True if an input parameter exists in the current request input."""
        return key in self._current_input_mapping()

    def boolean(self, key: str, default: bool = False) -> bool:
        """
        Parse an input parameter as a boolean.
        Checks loaded input, parsed form fields, parsed JSON body, and query parameters.
        """
        if not isinstance(key, str):
            raise TypeError(f"Request.boolean() key must be str, got {type(key).__name__}.")
        raw: Any = None
        found = False

        if self._input_loaded:
            if key in self._input_cache:
                raw = self._input_cache[key]
                found = True
        else:
            if (
                self._form is not None
                and key in self._form.fields_list
                and self._form.fields_list[key]
            ):
                vals = self._form.fields_list[key]
                raw = vals[-1]
                found = True
            elif (
                self._json_parsed
                and isinstance(self._json, dict)
                and key in self._json
            ):
                raw = self._json[key]
                found = True
            elif key in self.query_params:
                raw = self.query_params[key]
                found = True

        if not found or raw is None:
            return default
        if isinstance(raw, list):
            if not raw:
                return default
            raw = raw[-1]
        if isinstance(raw, bool):
            return raw
        if isinstance(raw, (int, float)):
            if not math.isfinite(raw):
                return default
            return raw != 0
        if isinstance(raw, str):
            lowered = raw.strip().lower()
            if lowered in {"1", "true", "on", "yes"}:
                return True
            if lowered in {"0", "false", "off", "no", ""}:
                return False
        return default

    def route(self, param: str | None = None, default: Any = None) -> Any:
        """Return a specific matched route path parameter, or all path parameters if omitted."""
        if param is None:
            return dict(self.path_params)
        return self.path_params.get(param, default)

    def is_(self, *patterns: str) -> bool:
        """Return ``True`` if the request path matches any of the wildcard ``patterns``."""
        normalized_path = self.path.lstrip("/")
        for pattern in patterns:
            if not isinstance(pattern, str):
                raise TypeError(
                    f"Request.is_() patterns must be strings, got {type(pattern).__name__}."
                )
            if len(pattern) > _MAX_PATH_PATTERN_LENGTH:
                raise ValueError(
                    f"Request.is_() pattern exceeds maximum length of {_MAX_PATH_PATTERN_LENGTH}."
                )
            if not pattern:
                continue
            normalized_pattern = pattern.lstrip("/")
            if _wildcard_match(normalized_pattern, normalized_path):
                return True
        return False

    def is_json(self) -> bool:
        """Return ``True`` if the request ``Content-Type`` denotes a JSON payload."""
        media_type = self.headers.get("content-type", "").split(";", 1)[0].strip().lower()
        return _is_json_media_type(media_type)

    def ajax(self) -> bool:
        """Return ``True`` if the request was sent with ``X-Requested-With: XMLHttpRequest``."""
        return self.headers.get("x-requested-with", "").strip().lower() == "xmlhttprequest"

    def _accept_entries(self) -> list[tuple[str, float, int, int]]:
        if self._cached_accept_entries is None:
            raw_accept = ", ".join(self.headers.getlist("accept"))
            self._cached_accept_entries = _parse_accept_header(raw_accept)
        return self._cached_accept_entries

    def wants_json(self) -> bool:
        """Return ``True`` if the client's highest-priority ``Accept`` media range is JSON."""
        entries = self._accept_entries()
        if not entries:
            return False
        return _is_json_media_type(entries[0][0])

    def accepts_any_content_type(self) -> bool:
        """Return ``True`` if ``Accept`` is missing or accepts ``*/*``."""
        raw_values = self.headers.getlist("accept")
        if not raw_values or all(not v.strip() for v in raw_values):
            return True
        entries = self._accept_entries()
        return bool(entries) and entries[0][0] == "*/*"

    def expects_json(self) -> bool:
        """Return ``True`` if the request probably expects a JSON response."""
        return (self.ajax() and self.accepts_any_content_type()) or self.wants_json()

    def prefers_html(self) -> bool:
        """Return ``True`` if the client's highest-priority ``Accept`` media range is HTML."""
        entries = self._accept_entries()
        if not entries:
            return False
        return _is_html_media_type(entries[0][0])

    @overload
    async def validate(
        self,
        schema: type[_TargetSchemaT],
        messages: Mapping[str, str] | None = None,
        *,
        registry: RuleRegistry | None = None,
        stop_on_first_error: bool = False,
    ) -> _TargetSchemaT: ...

    @overload
    async def validate(
        self,
        schema: Mapping[str, Any],
        messages: Mapping[str, str] | None = None,
        *,
        registry: RuleRegistry | None = None,
        stop_on_first_error: bool = False,
        schema_cls: type[_TargetSchemaT],
    ) -> _TargetSchemaT: ...

    @overload
    async def validate(
        self,
        schema: Mapping[str, Any],
        messages: Mapping[str, str] | None = None,
        *,
        registry: RuleRegistry | None = None,
        stop_on_first_error: bool = False,
        schema_cls: None = None,
    ) -> ValidatedData: ...

    async def validate(
        self,
        schema: Mapping[str, Any] | type[_TargetSchemaT],
        messages: Mapping[str, str] | None = None,
        *,
        registry: RuleRegistry | None = None,
        stop_on_first_error: bool = False,
        schema_cls: type[_TargetSchemaT] | None = None,
    ) -> ValidatedData | _TargetSchemaT:
        """
        Validate incoming request input against a rule mapping or `BaseSchema` class,
        raising `ValidationException` (HTTP 422) on failure.
        """
        if isinstance(schema, Mapping):
            result = await _validate_input(
                self,
                schema,
                registry=registry,
                messages=messages,
                stop_on_first_error=stop_on_first_error,
            )
            passed = result.raise_if_failed()
            if schema_cls is not None:
                return passed.validated(schema_cls)
            return passed.validated()
        if not _has_concrete_schema_marker(schema):
            raise TypeError(
                f"Expected a validation mapping or BaseSchema subclass, got {schema!r}."
            )
        return await schema.from_request(
            self,
            stop_on_first_error=stop_on_first_error,
        )

    def __getattr__(self, name: str) -> Any:
        if not name.startswith("_") and name not in self._RESERVED_INPUT_ATTRS:
            mapping = self._current_input_mapping()
            if name in mapping:
                return mapping[name]
        raise AttributeError(
            f"'{type(self).__name__}' object has no attribute '{name}'"
        )

    async def close(self) -> None:
        if self._form is not None:
            try:
                await self._form.close()
            finally:
                self._form = None
