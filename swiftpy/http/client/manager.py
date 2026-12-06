"""
Container-scoped HTTP client manager for connection pooling, global defaults, and macros.
"""

from __future__ import annotations

import asyncio
import contextlib
import keyword
import logging
from collections.abc import Callable, Generator, Mapping
from enum import Enum
from typing import TYPE_CHECKING, Any, ClassVar, Final, Literal

import httpx

from swiftpy.core.config import Config
from swiftpy.core.container import get_container
from swiftpy.http.client._options import (
    EPHEMERAL_CLIENT_OPTION_KEYS,
    clone_cookie_option,
    normalize_and_validate_options,
    validate_non_negative_seconds,
)
from swiftpy.http.client.uri_template import reject_control_chars

if TYPE_CHECKING:
    from swiftpy.http.client.request import HttpRequest
    from swiftpy.http.client.response import HttpResponse

logger = logging.getLogger("swiftpy.http.client")

DEFAULT_HTTP_TIMEOUT: Final[float] = 30.0
DEFAULT_HTTP_CONNECT_TIMEOUT: Final[float] = 10.0
DEFAULT_TRUNCATE_EXCEPTIONS_AT: Final[int] = 120

_ALLOWED_REDIRECT_SCHEMES: Final[frozenset[str]] = frozenset({"http", "https"})
_CROSS_ORIGIN_STRIPPED_HEADERS: Final[frozenset[str]] = frozenset(
    {
        "api-key",
        "authorization",
        "cookie",
        "proxy-authorization",
        "x-access-token",
        "x-api-key",
        "x-auth-token",
    }
)


class UnsetTruncation(Enum):
    """Sentinel enum distinguishing omitted truncation arguments from explicit ``None``."""

    UNSET = "UNSET"


UNSET_TRUNCATION: Final[Literal[UnsetTruncation.UNSET]] = UnsetTruncation.UNSET


class _StatelessCookies(httpx.Cookies):
    """
    No-op cookie jar preventing cross-request ``Set-Cookie`` persistence and
    unbounded memory accumulation on shared ``httpx.AsyncClient`` pools.
    """

    def extract_cookies(self, response: httpx.Response) -> None:
        return

    def set_cookie_header(self, request: httpx.Request) -> None:
        return


async def _validate_outbound_request_hook(request: httpx.Request) -> None:
    """Reject non-HTTP(S) schemes and control characters on every outbound hop (including redirects)."""
    scheme = request.url.scheme.lower()
    if scheme not in _ALLOWED_REDIRECT_SCHEMES:
        raise httpx.UnsupportedProtocol(
            f"Unsupported URL scheme {request.url.scheme!r}; only 'http' and 'https' are allowed."
        )
    reject_control_chars(str(request.url), label="URL")


class _SwiftPyAsyncClient(httpx.AsyncClient):
    """
    ``httpx.AsyncClient`` subclass adding cross-origin and scheme-downgrade
    credential header stripping for custom API-key headers.
    """

    def _redirect_headers(
        self,
        request: httpx.Request,
        url: httpx.URL,
        method: str,
    ) -> httpx.Headers:
        headers = super()._redirect_headers(request, url, method)
        same_origin = (
            request.url.scheme.lower() == url.scheme.lower()
            and request.url.host.lower() == url.host.lower()
            and request.url.port == url.port
        )
        scheme_downgrade = (
            request.url.scheme.lower() == "https" and url.scheme.lower() != "https"
        )
        if not same_origin or scheme_downgrade:
            for hdr_name in _CROSS_ORIGIN_STRIPPED_HEADERS:
                headers.pop(hdr_name, None)
        return headers


def validate_truncation_length(length: object) -> int | None:
    """Validate an exception message truncation threshold (positive int or None)."""
    if length is None:
        return None
    if isinstance(length, bool) or not isinstance(length, int) or length < 1:
        raise ValueError(
            f"Exception truncation length must be a positive int or None, got {length!r}"
        )
    return length


def _validate_macro_name(name: object, reserved: frozenset[str]) -> str:
    if not isinstance(name, str):
        raise TypeError(f"Macro name must be a str, got {type(name).__name__}")
    if not name or not name.isidentifier() or keyword.iskeyword(name):
        raise ValueError(f"Macro name must be a valid Python identifier, got {name!r}")
    if name.startswith("_"):
        raise ValueError(
            f"Macro name cannot start with '_' or dunder prefix, got {name!r}"
        )
    if name in reserved:
        raise ValueError(
            f"Macro name {name!r} cannot shadow built-in Http facade attribute."
        )
    return name


class HttpClientManager:
    """
    Shared outbound HTTP client manager holding the pooled ``httpx.AsyncClient``,
    global request/response middleware, global client options, macros, and
    exception message truncation defaults.

    Isolated per ``Application`` via the DI container, with a process-level fallback
    singleton only when invoked outside a bootstrapped ``Application``.
    """

    _instance: ClassVar[HttpClientManager | None] = None

    _RESERVED_FACADE_ATTRS: ClassVar[frozenset[str]] = frozenset(
        {
            "accept",
            "accept_json",
            "aclose",
            "as_form",
            "as_json",
            "as_multipart",
            "attach",
            "base_url",
            "batch",
            "call_macro",
            "connect_timeout",
            "content_type",
            "dd",
            "delete",
            "dont_truncate_exceptions",
            "dump",
            "fake",
            "flush_macros",
            "get",
            "global_options",
            "global_request_middleware",
            "global_response_middleware",
            "has_macro",
            "head",
            "is_faked",
            "macro",
            "mro",
            "patch",
            "pool",
            "post",
            "put",
            "replace_headers",
            "reset_globals",
            "response",
            "restore",
            "retry",
            "send",
            "sequence",
            "timeout",
            "truncate_exceptions_at",
            "with_basic_auth",
            "with_body",
            "with_digest_auth",
            "with_header",
            "with_headers",
            "with_middleware",
            "with_options",
            "with_query_parameters",
            "with_request_middleware",
            "with_response_middleware",
            "with_token",
            "with_url_parameters",
        }
    )

    def __init__(
        self,
        config: Config | None = None,
        client: httpx.AsyncClient | None = None,
    ) -> None:
        if config is None:
            try:
                self._config = Config.get_instance()
            except RuntimeError:
                self._config = Config()
        else:
            self._config = config

        self._client: httpx.AsyncClient | None = client
        self._owns_client: bool = client is None
        self._external_client: bool = client is not None
        self._retired_clients: list[httpx.AsyncClient] = []
        self._in_flight_counts: dict[int, int] = {}
        self._closing_tasks: set[asyncio.Task[None]] = set()

        self._global_request_middleware: list[Callable[[HttpRequest], Any]] = []
        self._global_response_middleware: list[Callable[[HttpResponse], Any]] = []
        self._global_options: dict[str, Any] = {}
        self._macros: dict[str, Callable[..., Any]] = {}

        raw_truncate = self._config.get(
            "http.client.truncate_exceptions_at",
            DEFAULT_TRUNCATE_EXCEPTIONS_AT,
        )
        self._truncate_exceptions_at: int | None = validate_truncation_length(
            raw_truncate
        )

    @property
    def default_timeout(self) -> float:
        raw = self._config.get("http.client.timeout", DEFAULT_HTTP_TIMEOUT)
        return validate_non_negative_seconds(raw, label="http.client.timeout")

    @property
    def default_connect_timeout(self) -> float:
        raw = self._config.get(
            "http.client.connect_timeout", DEFAULT_HTTP_CONNECT_TIMEOUT
        )
        return validate_non_negative_seconds(raw, label="http.client.connect_timeout")

    @property
    def max_connections(self) -> int:
        raw = self._config.get("http.client.max_connections", 100)
        if isinstance(raw, bool) or not isinstance(raw, int) or raw < 1:
            raise ValueError(f"http.client.max_connections must be int >= 1, got {raw!r}")
        return raw

    @property
    def max_keepalive_connections(self) -> int:
        raw = self._config.get("http.client.max_keepalive_connections", 20)
        if isinstance(raw, bool) or not isinstance(raw, int) or raw < 0:
            raise ValueError(
                f"http.client.max_keepalive_connections must be int >= 0, got {raw!r}"
            )
        return raw

    @property
    def keepalive_expiry(self) -> float:
        raw = self._config.get("http.client.keepalive_expiry", 30.0)
        return validate_non_negative_seconds(
            raw, label="http.client.keepalive_expiry"
        )

    @property
    def default_follow_redirects(self) -> bool:
        raw = self._config.get("http.client.follow_redirects", True)
        if not isinstance(raw, bool):
            raise TypeError(
                f"http.client.follow_redirects must be bool, got {type(raw).__name__}"
            )
        return raw

    @property
    def default_max_redirects(self) -> int:
        raw = self._config.get("http.client.max_redirects", 20)
        if isinstance(raw, bool) or not isinstance(raw, int) or raw < 0:
            raise ValueError(f"http.client.max_redirects must be int >= 0, got {raw!r}")
        return raw

    @property
    def default_verify(self) -> bool | str:
        raw = self._config.get("http.client.verify", True)
        if isinstance(raw, bool):
            return raw
        if isinstance(raw, str):
            if not raw.strip():
                raise ValueError("http.client.verify CA bundle path must not be empty.")
            reject_control_chars(raw, label="http.client.verify")
            return raw
        raise TypeError(
            f"http.client.verify must be bool or CA bundle path str, got {type(raw).__name__}"
        )

    @classmethod
    def get_instance(cls) -> HttpClientManager:
        """
        Retrieve the active ``HttpClientManager`` singleton from the DI container
        when available, falling back to a shared standalone instance otherwise.
        """
        try:
            container = get_container()
            if container.has(cls):
                return container.resolve(cls)
        except RuntimeError:
            pass

        if cls._instance is None:
            cls._instance = cls()
        return cls._instance

    @classmethod
    def set_instance(cls, manager: HttpClientManager | None) -> None:
        """Set or clear the standalone fallback ``HttpClientManager`` (primarily for testing)."""
        cls._instance = manager

    def _schedule_client_close(self, client: httpx.AsyncClient) -> bool:
        """Schedule asynchronous closure of a drained retired client when an event loop is running."""
        if client.is_closed:
            return True
        try:
            loop = asyncio.get_running_loop()
        except RuntimeError:
            return False

        task = loop.create_task(client.aclose())
        self._closing_tasks.add(task)

        def _on_close_done(done_task: asyncio.Task[None]) -> None:
            self._closing_tasks.discard(done_task)
            if not done_task.cancelled():
                exc = done_task.exception()
                if exc is not None:
                    logger.exception("Failed closing retired HTTP client", exc_info=exc)

        task.add_done_callback(_on_close_done)
        return True

    def _drain_idle_retired_clients(self) -> None:
        if not self._retired_clients:
            return
        remaining: list[httpx.AsyncClient] = []
        for client in self._retired_clients:
            if client.is_closed:
                continue
            if self._in_flight_counts.get(id(client), 0) == 0 and self._schedule_client_close(
                client
            ):
                continue
            remaining.append(client)
        self._retired_clients = remaining

    @contextlib.contextmanager
    def _track_client_use(self, client: httpx.AsyncClient) -> Generator[None]:
        cid = id(client)
        self._in_flight_counts[cid] = self._in_flight_counts.get(cid, 0) + 1
        try:
            yield
        finally:
            remaining_count = self._in_flight_counts.get(cid, 1) - 1
            if remaining_count <= 0:
                self._in_flight_counts.pop(cid, None)
                if client in self._retired_clients and self._schedule_client_close(client):
                    self._retired_clients = [c for c in self._retired_clients if c is not client]
            else:
                self._in_flight_counts[cid] = remaining_count

    def _retire_owned_client(self) -> None:
        if self._owns_client and self._client is not None:
            old_client = self._client
            self._client = None
            if not old_client.is_closed:
                if (
                    self._in_flight_counts.get(id(old_client), 0) == 0
                    and self._schedule_client_close(old_client)
                ):
                    return
                self._retired_clients.append(old_client)

    def _build_client_kwargs(
        self,
        options: Mapping[str, Any],
    ) -> dict[str, Any]:
        limits = options.get(
            "limits",
            httpx.Limits(
                max_connections=self.max_connections,
                max_keepalive_connections=self.max_keepalive_connections,
                keepalive_expiry=self.keepalive_expiry,
            ),
        )
        follow_redirects = options.get("follow_redirects", self.default_follow_redirects)
        max_redirects = options.get("max_redirects", self.default_max_redirects)
        verify = options.get("verify", self.default_verify)

        has_explicit_connect = "connect_timeout" in options
        default_timeout_opt = options.get("timeout", self.default_timeout)
        default_connect_opt = options.get(
            "connect_timeout", self.default_connect_timeout
        )
        if isinstance(default_timeout_opt, httpx.Timeout):
            if has_explicit_connect:
                timeout_obj = httpx.Timeout(
                    connect=default_connect_opt,
                    read=default_timeout_opt.read,
                    write=default_timeout_opt.write,
                    pool=default_timeout_opt.pool,
                )
            else:
                timeout_obj = default_timeout_opt
        elif default_timeout_opt is None:
            timeout_obj = httpx.Timeout(None, connect=default_connect_opt)
        else:
            if default_connect_opt is None:
                effective_connect: float | None = None
            elif has_explicit_connect:
                effective_connect = float(default_connect_opt)
            else:
                effective_connect = min(
                    float(default_timeout_opt), float(default_connect_opt)
                )
            timeout_obj = httpx.Timeout(
                float(default_timeout_opt),
                connect=effective_connect,
            )

        kwargs: dict[str, Any] = {
            "limits": limits,
            "timeout": timeout_obj,
            "follow_redirects": follow_redirects,
            "max_redirects": max_redirects,
            "verify": verify,
            "cookies": _StatelessCookies(),
            "event_hooks": {"request": [_validate_outbound_request_hook]},
        }
        for key in ("cert", "proxy", "http2", "trust_env", "transport"):
            if key in options and options[key] is not None:
                kwargs[key] = options[key]
        return kwargs

    def get_client(self) -> httpx.AsyncClient:
        """
        Retrieve the shared ``httpx.AsyncClient``, lazily instantiating it on
        first use or after closure.
        """
        if self._external_client:
            if self._client is None or self._client.is_closed:
                raise RuntimeError("Injected httpx.AsyncClient is closed.")
            return self._client

        self._drain_idle_retired_clients()
        if self._client is None or self._client.is_closed:
            kwargs = self._build_client_kwargs(self._global_options)
            self._client = _SwiftPyAsyncClient(**kwargs)
            self._owns_client = True
        return self._client

    def build_ephemeral_client(
        self,
        merged_options: Mapping[str, Any],
    ) -> httpx.AsyncClient:
        """Construct a single-use ``httpx.AsyncClient`` for transport-level overrides."""
        kwargs = self._build_client_kwargs(merged_options)
        return _SwiftPyAsyncClient(**kwargs)

    def add_global_request_middleware(
        self,
        middleware: Callable[[HttpRequest], Any],
    ) -> None:
        if not callable(middleware):
            raise TypeError(
                f"Global request middleware must be callable, got {type(middleware).__name__}"
            )
        self._global_request_middleware.append(middleware)

    def add_global_response_middleware(
        self,
        middleware: Callable[[HttpResponse], Any],
    ) -> None:
        if not callable(middleware):
            raise TypeError(
                f"Global response middleware must be callable, got {type(middleware).__name__}"
            )
        self._global_response_middleware.append(middleware)

    def global_request_middlewares(self) -> tuple[Callable[[HttpRequest], Any], ...]:
        return tuple(self._global_request_middleware)

    def global_response_middlewares(self) -> tuple[Callable[[HttpResponse], Any], ...]:
        return tuple(self._global_response_middleware)

    def set_global_options(self, options: Mapping[str, Any]) -> None:
        validated = normalize_and_validate_options(options)
        if any(k in EPHEMERAL_CLIENT_OPTION_KEYS for k in validated):
            if self._external_client:
                raise RuntimeError(
                    "Cannot change transport-level global_options when using an injected external httpx.AsyncClient."
                )
            self._retire_owned_client()
        self._global_options.update(validated)

    def global_options(self) -> dict[str, Any]:
        return {
            k: (clone_cookie_option(v) if k == "cookies" else v)
            for k, v in self._global_options.items()
        }

    def register_macro(self, name: str, callback: Callable[..., Any]) -> None:
        valid_name = _validate_macro_name(name, self._RESERVED_FACADE_ATTRS)
        if not callable(callback):
            raise TypeError(
                f"Http macro callback must be callable, got {type(callback).__name__}"
            )
        self._macros[valid_name] = callback

    def has_macro(self, name: str) -> bool:
        return isinstance(name, str) and name in self._macros

    def get_macro(self, name: str) -> Callable[..., Any] | None:
        return self._macros.get(name)

    def flush_macros(self) -> None:
        self._macros.clear()

    def set_truncation(self, length: int | None) -> None:
        self._truncate_exceptions_at = validate_truncation_length(length)

    def reset_truncation(self) -> None:
        raw_truncate = self._config.get(
            "http.client.truncate_exceptions_at",
            DEFAULT_TRUNCATE_EXCEPTIONS_AT,
        )
        self._truncate_exceptions_at = validate_truncation_length(raw_truncate)

    def truncation_length(self) -> int | None:
        return self._truncate_exceptions_at

    def reset(self) -> None:
        """Clear global middleware, global options, macros, and restore truncation defaults."""
        self._global_request_middleware.clear()
        self._global_response_middleware.clear()
        if any(k in EPHEMERAL_CLIENT_OPTION_KEYS for k in self._global_options):
            self._retire_owned_client()
        self._global_options.clear()
        self._macros.clear()
        self.reset_truncation()

    async def aclose(self) -> None:
        """Close the manager-owned connection pool(s) cleanly."""
        pending_tasks = list(self._closing_tasks)
        to_close: list[httpx.AsyncClient] = list(self._retired_clients)
        self._retired_clients.clear()
        if self._owns_client and self._client is not None:
            to_close.append(self._client)
            self._client = None

        async with contextlib.AsyncExitStack() as stack:
            for client in to_close:
                if not client.is_closed:
                    stack.push_async_callback(client.aclose)

        if pending_tasks:
            await asyncio.gather(*pending_tasks, return_exceptions=True)


__all__ = [
    "DEFAULT_HTTP_CONNECT_TIMEOUT",
    "DEFAULT_HTTP_TIMEOUT",
    "DEFAULT_TRUNCATE_EXCEPTIONS_AT",
    "UNSET_TRUNCATION",
    "HttpClientManager",
    "UnsetTruncation",
    "validate_truncation_length",
]
