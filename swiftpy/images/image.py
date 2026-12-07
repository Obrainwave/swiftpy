"""
Immutable, async-first fluent ``Image`` API for SwiftPY.
"""

from __future__ import annotations

import asyncio
import base64
import binascii
import inspect
import ipaddress
import logging
import os
import socket
import ssl
import stat
from collections.abc import (
    AsyncIterable,
    AsyncIterator,
    Awaitable,
    Callable,
    Iterable,
    Mapping,
)
from pathlib import Path
from typing import TYPE_CHECKING, Any, Final, Literal, overload
from urllib.parse import urljoin

import httpcore
import httpx

from swiftpy.core.config import ConfigurationError
from swiftpy.http.client._options import (
    validate_outbound_header_name,
    validate_outbound_header_value,
)
from swiftpy.http.client.exceptions import HttpClientException
from swiftpy.http.client.facade import Http
from swiftpy.http.client.manager import (
    _CROSS_ORIGIN_STRIPPED_HEADERS,
    HttpClientManager,
)
from swiftpy.http.client.uri_template import validate_url
from swiftpy.images._storage_bridge import (
    ImageDiskProtocol,
    generate_storage_name,
    normalize_storage_path,
    public_visibility_value,
    resolve_disk,
    traversal_error_type,
    valid_visibility_values,
)
from swiftpy.images.drivers.base import EncodedImageResult
from swiftpy.images.exceptions import (
    ImageDecodeError,
    ImageOperationError,
    ImageSecurityError,
    ImageSourceError,
)
from swiftpy.images.formats import (
    ImageFormatSpec,
    normalize_format,
    parse_background_color,
)
from swiftpy.images.manager import ImageManager
from swiftpy.images.pipeline import (
    MAX_PIPELINE_OPERATIONS,
    BlurOp,
    ContainOp,
    CoverOp,
    CropOp,
    FlipOp,
    GrayscaleOp,
    ImageOperation,
    OrientOp,
    ResizeOp,
    RotateOp,
    ScaleOp,
    SharpenOp,
    clamp_quality,
    validate_amount_0_100,
    validate_finite_number,
    validate_non_negative_int,
    validate_positive_int,
)

if TYPE_CHECKING:
    from swiftpy.filesystem.disk import StorageDisk
    from swiftpy.filesystem.uploads.uploaded_file import UploadedFile

logger = logging.getLogger("swiftpy.images")

_DISALLOWED_HOST_SUFFIXES: Final[tuple[str, ...]] = (
    ".localhost",
    ".local",
    ".internal",
)
_REDIRECT_STATUS_CODES: Final[frozenset[int]] = frozenset({301, 302, 303, 307, 308})
_FORBIDDEN_IMAGE_URL_HEADERS: Final[frozenset[str]] = frozenset(
    {"host", "content-length", "transfer-encoding"}
)
_EAGER_BASE64_THRESHOLD: Final[int] = 65_536
_DEFAULT_SSL_CONTEXT: ssl.SSLContext | None = None


async def _get_ssl_context(
    *,
    verify: ssl.SSLContext | str | bool = True,
    cert: Any = None,
) -> ssl.SSLContext:
    """Resolve an ``ssl.SSLContext`` off the event loop, caching the default bundle."""
    global _DEFAULT_SSL_CONTEXT
    if verify is True and cert is None:
        cached = _DEFAULT_SSL_CONTEXT
        if cached is not None:
            return cached
        ctx = await asyncio.to_thread(
            httpx.create_ssl_context, verify=True, trust_env=False
        )
        _DEFAULT_SSL_CONTEXT = ctx
        return ctx
    return await asyncio.to_thread(
        httpx.create_ssl_context, verify=verify, cert=cert, trust_env=False
    )


def _decode_base64_payload(payload: str, *, max_input_bytes: int | None) -> bytes:
    """Strip whitespace and validate/decode Base64 payload bytes."""
    compact = "".join(payload.split())
    if not compact:
        raise ImageDecodeError("Base64 image payload must not be empty.")
    if max_input_bytes is not None:
        max_b64_len = ((max_input_bytes + 2) // 3) * 4 + 4
        if len(compact) > max_b64_len:
            raise ImageSourceError(
                f"Base64 image payload exceeds maximum allowed size of {max_input_bytes} bytes."
            )
    try:
        decoded = base64.b64decode(compact, validate=True)
    except (binascii.Error, ValueError) as exc:
        raise ImageDecodeError(f"Invalid Base64 image data: {exc}") from exc
    if not decoded:
        raise ImageDecodeError("Decoded Base64 image payload is empty.")
    if max_input_bytes is not None and len(decoded) > max_input_bytes:
        raise ImageSourceError(
            f"Decoded Base64 image size ({len(decoded)} bytes) exceeds limit of {max_input_bytes} bytes."
        )
    return decoded


def _read_local_image_file(path: Path, max_input_bytes: int) -> bytes:
    """Open via ``os.open`` + ``os.fstat`` inside a worker thread to prevent TOCTOU/FIFO blocking."""
    flags = os.O_RDONLY | getattr(os, "O_NONBLOCK", 0)
    try:
        fd = os.open(path, flags)
    except OSError as exc:
        raise ImageSourceError(f"Unable to read image file {str(path)!r}: {exc}") from exc

    try:
        st = os.fstat(fd)
        if not stat.S_ISREG(st.st_mode):
            raise ImageSourceError(
                f"Image path {str(path)!r} is not a regular file."
            )
        if st.st_size <= 0:
            raise ImageSourceError(f"Image file {str(path)!r} is empty.")
        if st.st_size > max_input_bytes:
            raise ImageSourceError(
                f"Image file {str(path)!r} size ({st.st_size} bytes) exceeds limit of {max_input_bytes} bytes."
            )
    except BaseException:
        os.close(fd)
        raise

    try:
        with os.fdopen(fd, "rb") as handle:
            data = handle.read(max_input_bytes + 1)
    except OSError as exc:
        raise ImageSourceError(f"Unable to read image file {str(path)!r}: {exc}") from exc
    if not data:
        raise ImageSourceError(f"Image file {str(path)!r} is empty.")
    if len(data) > max_input_bytes:
        raise ImageSourceError(
            f"Image file {str(path)!r} exceeds limit of {max_input_bytes} bytes."
        )
    return data


def _parse_ip_literal(
    lowered_host: str,
) -> ipaddress.IPv4Address | ipaddress.IPv6Address | None:
    """Parse standard IPv4/IPv6 literals plus alternative IPv4 forms (decimal/octal/hex/short)."""
    try:
        return ipaddress.ip_address(lowered_host)
    except ValueError:
        pass
    try:
        packed = socket.inet_aton(lowered_host)
    except OSError:
        return None
    return ipaddress.IPv4Address(packed)


def _is_disallowed_ip(ip_obj: ipaddress.IPv4Address | ipaddress.IPv6Address) -> bool:
    if isinstance(ip_obj, ipaddress.IPv6Address) and ip_obj.ipv4_mapped is not None:
        ip_obj = ip_obj.ipv4_mapped
    return (
        ip_obj.is_private
        or ip_obj.is_loopback
        or ip_obj.is_link_local
        or ip_obj.is_multicast
        or ip_obj.is_reserved
        or ip_obj.is_unspecified
        or not ip_obj.is_global
    )


def _effective_url_port(parsed_url: httpx.URL) -> int:
    if parsed_url.port is not None:
        return parsed_url.port
    return 443 if parsed_url.scheme.lower() == "https" else 80


def _strip_redirect_headers(
    headers: dict[str, str],
    prev_url: httpx.URL,
    next_url: httpx.URL,
) -> dict[str, str]:
    """Strip sensitive auth/cookie headers on cross-origin or HTTPS->HTTP redirects."""
    same_origin = (
        prev_url.scheme.lower() == next_url.scheme.lower()
        and prev_url.host.lower() == next_url.host.lower()
        and _effective_url_port(prev_url) == _effective_url_port(next_url)
    )
    scheme_downgrade = (
        prev_url.scheme.lower() == "https" and next_url.scheme.lower() != "https"
    )
    if same_origin and not scheme_downgrade:
        return headers
    return {
        k: v
        for k, v in headers.items()
        if k.lower() not in _CROSS_ORIGIN_STRIPPED_HEADERS
    }


async def _resolve_and_validate_url(
    url: str,
    *,
    allow_private_urls: bool,
) -> tuple[str, int, tuple[str, ...]]:
    """Validate URL via ``httpx.URL`` (UTS-46 IDNA normalized) and return ``(host, port, pinned_ips)``."""
    validate_url(url, allow_relative=False)
    try:
        parsed_url = httpx.URL(url)
    except httpx.InvalidURL as exc:
        raise ImageSecurityError(f"Invalid image URL {url!r}: {exc}") from exc

    scheme = parsed_url.scheme.lower()
    if scheme not in {"http", "https"}:
        raise ImageSecurityError(
            f"Unsupported image URL scheme {parsed_url.scheme!r}; only 'http' and 'https' are allowed."
        )

    hostname = parsed_url.host
    if not hostname:
        raise ImageSourceError(f"Image URL is missing a hostname: {url!r}.")

    port = parsed_url.port
    if port is not None and (port < 1 or port > 65535):
        raise ValueError(f"Image URL port must be between 1 and 65535, got {port!r}.")
    effective_port = _effective_url_port(parsed_url)

    lowered_host = hostname.rstrip(".").lower()
    if allow_private_urls:
        return lowered_host, effective_port, ()

    if (
        parsed_url.username
        or parsed_url.password
        or b"@" in parsed_url.netloc
    ):
        raise ImageSecurityError(
            "Image URL must not embed credentials when allow_private_urls is False."
        )

    if lowered_host == "localhost" or lowered_host.endswith(_DISALLOWED_HOST_SUFFIXES):
        raise ImageSecurityError(
            f"Blocked private or local image URL host {hostname!r}."
        )

    ip_literal = _parse_ip_literal(lowered_host)
    if ip_literal is not None:
        if _is_disallowed_ip(ip_literal):
            raise ImageSecurityError(
                f"Blocked non-public image URL IP address {hostname!r}."
            )
        return lowered_host, effective_port, (str(ip_literal),)

    if Http.is_faked():
        return lowered_host, effective_port, ()

    loop = asyncio.get_running_loop()
    try:
        addr_infos = await loop.getaddrinfo(
            hostname,
            effective_port,
            type=socket.SOCK_STREAM,
        )
    except socket.gaierror as exc:
        raise ImageSourceError(
            f"Failed to resolve host {hostname!r} for image URL: {exc}"
        ) from exc

    if not addr_infos:
        raise ImageSourceError(
            f"DNS lookup returned no addresses for image host {hostname!r}."
        )

    validated_ips: list[str] = []
    seen_ips: set[str] = set()
    for info in addr_infos:
        raw_ip = str(info[4][0]).split("%", 1)[0]
        try:
            resolved_ip = ipaddress.ip_address(raw_ip)
        except ValueError:
            continue
        if _is_disallowed_ip(resolved_ip):
            raise ImageSecurityError(
                f"Blocked image URL host {hostname!r} resolving to non-public address {raw_ip}."
            )
        canonical_ip = str(resolved_ip)
        if canonical_ip not in seen_ips:
            seen_ips.add(canonical_ip)
            validated_ips.append(canonical_ip)

    if not validated_ips:
        raise ImageSourceError(
            f"DNS lookup returned no usable IP addresses for image host {hostname!r}."
        )
    return lowered_host, effective_port, tuple(validated_ips)


async def _assert_safe_url(url: str, *, allow_private_urls: bool) -> None:
    """Validate scheme and block private/loopback/link-local SSRF targets."""
    await _resolve_and_validate_url(url, allow_private_urls=allow_private_urls)


class _SsrfPinnedNetworkBackend(httpcore.AsyncNetworkBackend):
    """Network backend that pins pre-validated public IPs to prevent DNS rebinding."""

    def __init__(self, pinned_hosts: dict[tuple[str, int], tuple[str, ...]]) -> None:
        self._pinned_hosts = pinned_hosts
        delegate = httpcore.AnyIOBackend()
        if not isinstance(delegate, httpcore.AsyncNetworkBackend):
            raise ImageSourceError(
                "Async HTTP transport requires 'anyio' network backend support."
            )
        self._delegate: httpcore.AsyncNetworkBackend = delegate

    async def connect_tcp(
        self,
        host: str,
        port: int,
        timeout: float | None = None,
        local_address: str | None = None,
        socket_options: Iterable[httpcore.SOCKET_OPTION] | None = None,
    ) -> httpcore.AsyncNetworkStream:
        lowered = host.rstrip(".").lower()
        targets = self._pinned_hosts.get((lowered, port))
        if targets is None:
            parsed = _parse_ip_literal(lowered)
            if parsed is None:
                raise ImageSecurityError(
                    f"Blocked unpinned image URL connect target {host!r}:{port}."
                )
            if _is_disallowed_ip(parsed):
                raise ImageSecurityError(
                    f"Blocked non-public image URL IP address {host!r}."
                )
            targets = (str(parsed),)

        if not targets:
            raise ImageSourceError(f"No validated IP addresses for {host!r}:{port}.")

        last_exc: Exception | None = None
        for target_ip in targets:
            ip_obj = ipaddress.ip_address(target_ip)
            if _is_disallowed_ip(ip_obj):
                raise ImageSecurityError(
                    f"Blocked non-public image URL IP address {target_ip}."
                )
            try:
                return await self._delegate.connect_tcp(
                    target_ip,
                    port,
                    timeout=timeout,
                    local_address=local_address,
                    socket_options=socket_options,
                )
            except (OSError, httpcore.ConnectError, httpcore.ConnectTimeout) as exc:
                last_exc = exc

        assert last_exc is not None
        raise last_exc

    async def connect_unix_socket(
        self,
        path: str,
        timeout: float | None = None,
        socket_options: Iterable[httpcore.SOCKET_OPTION] | None = None,
    ) -> httpcore.AsyncNetworkStream:
        raise ImageSecurityError("Unix domain sockets are not permitted for image URLs.")

    async def sleep(self, seconds: float) -> None:
        await self._delegate.sleep(seconds)


class _CoreAsyncResponseStream(httpx.AsyncByteStream):
    """``httpx.AsyncByteStream`` adapter over an ``httpcore`` async response stream."""

    def __init__(self, stream: AsyncIterable[bytes]) -> None:
        self._stream = stream

    async def __aiter__(self) -> AsyncIterator[bytes]:
        async for part in self._stream:
            yield part

    async def aclose(self) -> None:
        close_fn = getattr(self._stream, "aclose", None)
        if callable(close_fn):
            result = close_fn()
            if isinstance(result, Awaitable):
                await result


class _SsrfPinnedHTTPTransport(httpx.AsyncBaseTransport):
    """``httpx`` async transport wrapping ``httpcore.AsyncConnectionPool`` with SSRF DNS pinning."""

    def __init__(
        self,
        pinned_hosts: dict[tuple[str, int], tuple[str, ...]],
        *,
        ssl_context: ssl.SSLContext,
    ) -> None:
        self._pool = httpcore.AsyncConnectionPool(
            ssl_context=ssl_context,
            network_backend=_SsrfPinnedNetworkBackend(pinned_hosts),
        )

    async def handle_async_request(self, request: httpx.Request) -> httpx.Response:
        core_req = httpcore.Request(
            method=request.method,
            url=httpcore.URL(
                scheme=request.url.raw_scheme,
                host=request.url.raw_host,
                port=request.url.port,
                target=request.url.raw_path,
            ),
            headers=request.headers.raw,
            content=b"",
            extensions=request.extensions,
        )
        try:
            core_resp = await self._pool.handle_async_request(core_req)
        except httpcore.TimeoutException as exc:
            raise httpx.TimeoutException(str(exc), request=request) from exc
        except httpcore.NetworkError as exc:
            raise httpx.ConnectError(str(exc), request=request) from exc
        except httpcore.ProtocolError as exc:
            raise httpx.RemoteProtocolError(str(exc), request=request) from exc

        if not isinstance(core_resp.stream, AsyncIterable):
            raise httpx.RemoteProtocolError(
                "Unexpected synchronous response stream from async connection pool.",
                request=request,
            )

        return httpx.Response(
            status_code=core_resp.status,
            headers=core_resp.headers,
            stream=_CoreAsyncResponseStream(core_resp.stream),
            extensions=core_resp.extensions,
        )

    async def aclose(self) -> None:
        await self._pool.aclose()


def _accepts_two_args(callback: Callable[..., Any]) -> bool:
    """Return True if ``callback`` accepts at least two positional arguments."""
    try:
        sig = inspect.signature(callback)
    except (TypeError, ValueError):
        return False
    positional = 0
    for param in sig.parameters.values():
        if param.kind is inspect.Parameter.VAR_POSITIONAL:
            return True
        if param.kind in (
            inspect.Parameter.POSITIONAL_ONLY,
            inspect.Parameter.POSITIONAL_OR_KEYWORD,
        ):
            positional += 1
    return positional >= 2


def _reject_awaitable_sync_result(value: object, *, context: str) -> None:
    if isinstance(value, Awaitable):
        if inspect.iscoroutine(value):
            value.close()
        raise TypeError(f"{context} callbacks must be synchronous.")


class _ImageSource:
    """Shared lazy source descriptor with single-flight async byte caching."""

    def __init__(self, *, initial_bytes: bytes | None = None) -> None:
        self._cached_bytes: bytes | None = initial_bytes
        self._lock: asyncio.Lock | None = None

    @property
    def has_cached_bytes(self) -> bool:
        return self._cached_bytes is not None

    def uploaded_file(self) -> UploadedFile | None:
        return None

    async def load_bytes(
        self,
        *,
        manager: ImageManager,
    ) -> bytes:
        cached = self._cached_bytes
        if cached is not None:
            if len(cached) > manager.max_input_bytes:
                raise ImageSourceError(
                    f"Image source ({len(cached)} bytes) exceeds limit of {manager.max_input_bytes} bytes."
                )
            return cached

        if self._lock is None:
            self._lock = asyncio.Lock()

        async with self._lock:
            cached = self._cached_bytes
            if cached is not None:
                if len(cached) > manager.max_input_bytes:
                    raise ImageSourceError(
                        f"Image source ({len(cached)} bytes) exceeds limit of {manager.max_input_bytes} bytes."
                    )
                return cached
            loaded = await self._fetch_bytes(manager=manager)
            if not loaded:
                raise ImageSourceError("Image source returned empty bytes.")
            if len(loaded) > manager.max_input_bytes:
                raise ImageSourceError(
                    f"Image source ({len(loaded)} bytes) exceeds limit of {manager.max_input_bytes} bytes."
                )
            self._cached_bytes = loaded
            return loaded

    async def _fetch_bytes(self, *, manager: ImageManager) -> bytes:
        raise NotImplementedError


class _BytesSource(_ImageSource):
    def __init__(self, data: bytes) -> None:
        super().__init__(initial_bytes=data)


class _Base64Source(_ImageSource):
    """Lazy Base64 source decoding multi-kilobyte payloads off the event loop."""

    def __init__(self, payload: str) -> None:
        super().__init__()
        self._payload = payload

    async def _fetch_bytes(self, *, manager: ImageManager) -> bytes:
        return await asyncio.to_thread(
            _decode_base64_payload,
            self._payload,
            max_input_bytes=manager.max_input_bytes,
        )


class _PathSource(_ImageSource):
    def __init__(self, path: Path) -> None:
        super().__init__()
        self.path = path

    async def _fetch_bytes(self, *, manager: ImageManager) -> bytes:
        return await asyncio.to_thread(
            _read_local_image_file, self.path, manager.max_input_bytes
        )


class _UploadSource(_ImageSource):
    def __init__(self, uploaded: UploadedFile) -> None:
        super().__init__()
        self._uploaded = uploaded

    def uploaded_file(self) -> UploadedFile | None:
        return self._uploaded

    async def _fetch_bytes(self, *, manager: ImageManager) -> bytes:
        if self._uploaded.is_closed:
            raise ImageSourceError("Uploaded image file has already been closed.")
        real_size = await self._uploaded.get_real_size()
        if real_size <= 0:
            raise ImageSourceError("Uploaded image file is empty.")
        if real_size > manager.max_input_bytes:
            raise ImageSourceError(
                f"Uploaded image size ({real_size} bytes) exceeds limit of {manager.max_input_bytes} bytes."
            )
        await self._uploaded.seek(0)
        try:
            data = await self._uploaded.read()
        finally:
            try:
                await self._uploaded.seek(0)
            except (OSError, ValueError):
                pass
        return data


class _StorageSource(_ImageSource):
    def __init__(
        self,
        *,
        path: str,
        disk_name: str | None,
        disk_instance: ImageDiskProtocol | None,
    ) -> None:
        super().__init__()
        self.path = path
        self.disk_name = disk_name
        self.disk_instance = disk_instance

    async def _fetch_bytes(self, *, manager: ImageManager) -> bytes:
        target_disk = (
            self.disk_instance
            if self.disk_instance is not None
            else resolve_disk(self.disk_name)
        )
        try:
            file_size = await target_disk.size(self.path)
        except asyncio.CancelledError:
            raise
        except Exception as exc:
            raise ImageSourceError(
                f"Unable to load image {self.path!r} from storage disk {target_disk.name!r}: {exc}"
            ) from exc

        if file_size > manager.max_input_bytes:
            raise ImageSourceError(
                f"Stored image {self.path!r} size ({file_size} bytes) exceeds limit of {manager.max_input_bytes} bytes."
            )
        try:
            return await target_disk.get(self.path)
        except asyncio.CancelledError:
            raise
        except Exception as exc:
            raise ImageSourceError(
                f"Unable to read image {self.path!r} from storage disk {target_disk.name!r}: {exc}"
            ) from exc


class _UrlSource(_ImageSource):
    def __init__(
        self,
        *,
        url: str,
        timeout: float | None,
        headers: dict[str, str],
        allow_private_urls: bool | None,
    ) -> None:
        super().__init__()
        self.url = url
        self.timeout = timeout
        self.headers = headers
        self.allow_private_urls = allow_private_urls

    async def _fetch_bytes(self, *, manager: ImageManager) -> bytes:
        allow_private = (
            manager.allow_private_urls
            if self.allow_private_urls is None
            else self.allow_private_urls
        )
        effective_timeout = (
            manager.url_timeout if self.timeout is None else self.timeout
        )
        max_redirects = manager.max_url_redirects

        if Http.is_faked():
            return await self._fetch_via_http_facade(
                manager=manager,
                allow_private=allow_private,
                effective_timeout=effective_timeout,
                max_redirects=max_redirects,
            )

        global_opts = HttpClientManager.get_instance().global_options()
        ssl_context = await _get_ssl_context(
            verify=global_opts.get("verify", True),
            cert=global_opts.get("cert"),
        )

        pinned_hosts: dict[tuple[str, int], tuple[str, ...]] = {}
        transport: httpx.AsyncBaseTransport = (
            httpx.AsyncHTTPTransport(verify=ssl_context, trust_env=False)
            if allow_private
            else _SsrfPinnedHTTPTransport(pinned_hosts, ssl_context=ssl_context)
        )
        timeout_cfg = httpx.Timeout(
            effective_timeout,
            connect=min(effective_timeout, 10.0),
        )

        current_url = self.url
        active_headers = {
            k: v
            for k, v in self.headers.items()
            if k.lower() != "accept-encoding"
        }
        active_headers["Accept-Encoding"] = "identity"
        redirects_followed = 0

        async with httpx.AsyncClient(
            transport=transport,
            timeout=timeout_cfg,
            follow_redirects=False,
            trust_env=False,
        ) as client:
            while True:
                host_key, port_key, pinned_ips = await _resolve_and_validate_url(
                    current_url,
                    allow_private_urls=allow_private,
                )
                if not allow_private:
                    pinned_hosts[(host_key, port_key)] = pinned_ips

                try:
                    async with client.stream(
                        "GET",
                        current_url,
                        headers=active_headers,
                    ) as response:
                        next_url = self._check_response_headers(
                            current_url=current_url,
                            status_code=response.status_code,
                            location=response.headers.get("location", ""),
                            content_length=response.headers.get("content-length", ""),
                            redirects_followed=redirects_followed,
                            max_redirects=max_redirects,
                            max_input_bytes=manager.max_input_bytes,
                        )
                        if next_url is not None:
                            active_headers = _strip_redirect_headers(
                                active_headers,
                                httpx.URL(current_url),
                                httpx.URL(next_url),
                            )
                            active_headers["Accept-Encoding"] = "identity"
                            redirects_followed += 1
                            current_url = next_url
                            continue

                        chunks = bytearray()
                        async for chunk in response.aiter_bytes(chunk_size=65_536):
                            chunks.extend(chunk)
                            if len(chunks) > manager.max_input_bytes:
                                raise ImageSourceError(
                                    f"Remote image size exceeds limit of {manager.max_input_bytes} bytes."
                                )
                        return bytes(chunks)
                except (httpx.HTTPError, OSError) as exc:
                    raise ImageSourceError(
                        f"Failed to fetch remote image from {current_url!r}: {exc}"
                    ) from exc

    @staticmethod
    def _check_response_headers(
        *,
        current_url: str,
        status_code: int,
        location: str,
        content_length: str,
        redirects_followed: int,
        max_redirects: int,
        max_input_bytes: int,
    ) -> str | None:
        if status_code in _REDIRECT_STATUS_CODES:
            clean_location = location.strip()
            if not clean_location:
                raise ImageSourceError(
                    f"Remote image URL {current_url!r} returned redirect without Location header."
                )
            if redirects_followed >= max_redirects:
                raise ImageSecurityError(
                    f"Remote image URL exceeded maximum of {max_redirects} redirects."
                )
            try:
                joined = urljoin(current_url, clean_location)
                return validate_url(joined, allow_relative=False)
            except (TypeError, ValueError) as exc:
                raise ImageSecurityError(
                    f"Remote image redirect target {clean_location!r} is invalid: {exc}"
                ) from exc

        if status_code < 200 or status_code >= 300:
            raise ImageSourceError(
                f"Remote image request failed with HTTP status {status_code}."
            )

        raw_len = content_length.strip()
        if raw_len.isdigit() and int(raw_len) > max_input_bytes:
            raise ImageSourceError(
                f"Remote image Content-Length ({raw_len} bytes) exceeds limit of {max_input_bytes} bytes."
            )
        return None

    async def _fetch_via_http_facade(
        self,
        *,
        manager: ImageManager,
        allow_private: bool,
        effective_timeout: float,
        max_redirects: int,
    ) -> bytes:
        current_url = self.url
        active_headers = dict(self.headers)
        redirects_followed = 0

        while True:
            await _assert_safe_url(current_url, allow_private_urls=allow_private)
            pending = Http.timeout(effective_timeout).with_options(
                {"follow_redirects": False}
            )
            if active_headers:
                pending = pending.with_headers(active_headers)

            try:
                response = await pending.get(current_url)
            except HttpClientException as exc:
                raise ImageSourceError(
                    f"Failed to fetch remote image from {current_url!r}: {exc}"
                ) from exc

            next_url = self._check_response_headers(
                current_url=current_url,
                status_code=response.status(),
                location=response.header("location"),
                content_length=response.header("content-length"),
                redirects_followed=redirects_followed,
                max_redirects=max_redirects,
                max_input_bytes=manager.max_input_bytes,
            )
            if next_url is not None:
                active_headers = _strip_redirect_headers(
                    active_headers,
                    httpx.URL(current_url),
                    httpx.URL(next_url),
                )
                redirects_followed += 1
                current_url = next_url
                continue

            data = response.content()
            if len(data) > manager.max_input_bytes:
                raise ImageSourceError(
                    f"Remote image size ({len(data)} bytes) exceeds limit of {manager.max_input_bytes} bytes."
                )
            return data


def _extract_upload_source(image: Image) -> UploadedFile | None:
    return image._source.uploaded_file()


class Image:
    """
    Immutable, async-first fluent image manipulation value object.

    Note: Image manipulation can be CPU- and memory-intensive; consider offloading
    heavy image processing workloads to a background ``Job`` via ``QueueDispatcher``.
    """

    __slots__ = (
        "_dominant_color_cache",
        "_operations",
        "_quality",
        "_render_lock",
        "_rendered",
        "_source",
        "_target_format",
    )

    def __init__(
        self,
        *,
        source: _ImageSource,
        operations: tuple[ImageOperation, ...] = (),
        target_format: ImageFormatSpec | None = None,
        quality: int | None = None,
    ) -> None:
        self._source: _ImageSource = source
        self._operations: tuple[ImageOperation, ...] = operations
        self._target_format: ImageFormatSpec | None = target_format
        self._quality: int | None = quality
        self._rendered: EncodedImageResult | None = None
        self._dominant_color_cache: str | None = None
        self._render_lock: asyncio.Lock | None = None

    def _with_op(self, op: ImageOperation) -> Image:
        if len(self._operations) >= MAX_PIPELINE_OPERATIONS:
            raise ImageOperationError(
                f"Image transformation pipeline cannot exceed {MAX_PIPELINE_OPERATIONS} operations."
            )
        return Image(
            source=self._source,
            operations=(*self._operations, op),
            target_format=self._target_format,
            quality=self._quality,
        )

    def _with_output(
        self,
        *,
        target_format: ImageFormatSpec | None = None,
        quality: int | None = None,
        keep_format: bool = True,
        keep_quality: bool = True,
    ) -> Image:
        return Image(
            source=self._source,
            operations=self._operations,
            target_format=self._target_format if keep_format else target_format,
            quality=self._quality if keep_quality else quality,
        )

    @classmethod
    def from_bytes(cls, contents: bytes | bytearray | memoryview) -> Image:
        """Create an ``Image`` instance from raw image bytes."""
        if not isinstance(contents, (bytes, bytearray, memoryview)):
            raise TypeError(
                f"Image.from_bytes() expected bytes-like object, got {type(contents).__name__}."
            )
        raw = bytes(contents)
        if not raw:
            raise ImageSourceError("Image byte payload must not be empty.")
        return cls(source=_BytesSource(raw))

    @classmethod
    def from_base64(cls, encoded: str) -> Image:
        """Create an ``Image`` instance from a Base64 string or ``data:image/...;base64,...`` URI."""
        if not isinstance(encoded, str):
            raise TypeError(
                f"Image.from_base64() expected str, got {type(encoded).__name__}."
            )
        cleaned = encoded.strip()
        if not cleaned:
            raise ImageDecodeError("Base64 image payload must not be empty.")

        payload = cleaned
        if cleaned.lower().startswith("data:"):
            if "," not in cleaned:
                raise ImageDecodeError("Malformed Base64 data URI: missing comma separator.")
            header, payload = cleaned.split(",", 1)
            meta = header[5:].strip().lower()
            parts = [part.strip() for part in meta.split(";") if part.strip()]
            if "base64" not in parts:
                raise ImageDecodeError("Data URI must declare ';base64' encoding.")
            media_type = parts[0] if parts[0] != "base64" else ""
            if media_type == "image/svg+xml" or (
                media_type
                and not media_type.startswith("image/")
                and media_type != "application/octet-stream"
            ):
                raise ImageDecodeError(
                    f"Unsupported image data URI media type {media_type!r}."
                )

        if len(payload) <= _EAGER_BASE64_THRESHOLD:
            decoded = _decode_base64_payload(payload, max_input_bytes=None)
            return cls(source=_BytesSource(decoded))

        if not payload.strip():
            raise ImageDecodeError("Base64 image payload must not be empty.")
        return cls(source=_Base64Source(payload))

    @classmethod
    def from_path(cls, path: str | os.PathLike[str]) -> Image:
        """Create a lazy ``Image`` instance backed by a local filesystem path."""
        raw_path = os.fspath(path)
        if not isinstance(raw_path, str):
            raise TypeError(
                f"Image.from_path() expected str or PathLike[str], got {type(path).__name__}."
            )
        if "\x00" in raw_path:
            raise ImageSecurityError("Image path must not contain null bytes.")
        if not raw_path.strip():
            raise ImageSourceError("Image path must not be empty.")
        return cls(source=_PathSource(Path(raw_path)))

    @classmethod
    def from_url(
        cls,
        url: str,
        *,
        timeout: float | None = None,
        headers: Mapping[str, str] | None = None,
        allow_private_urls: bool | None = None,
    ) -> Image:
        """Create a lazy ``Image`` instance fetched over HTTP(S) with SSRF and size protections."""
        validated = validate_url(url, allow_relative=False)
        try:
            parsed = httpx.URL(validated)
        except httpx.InvalidURL as exc:
            raise ImageSecurityError(f"Invalid image URL {url!r}: {exc}") from exc
        if parsed.port is not None and (parsed.port < 1 or parsed.port > 65535):
            raise ValueError(
                f"Image URL port must be between 1 and 65535, got {parsed.port!r}."
            )
        resolved_timeout: float | None = None
        if timeout is not None:
            resolved_timeout = validate_finite_number(timeout, label="timeout")
            if resolved_timeout <= 0.0:
                raise ValueError(f"timeout must be positive, got {timeout!r}.")
        clean_headers: dict[str, str] = {}
        if headers is not None:
            if not isinstance(headers, Mapping):
                raise TypeError(
                    f"headers must be a mapping, got {type(headers).__name__}."
                )
            for key, val in headers.items():
                clean_key = validate_outbound_header_name(key)
                clean_val = validate_outbound_header_value(val)
                if clean_key.lower() in _FORBIDDEN_IMAGE_URL_HEADERS:
                    raise ValueError(
                        f"Header {clean_key!r} cannot be overridden on Image.from_url()."
                    )
                clean_headers[clean_key] = clean_val
        if allow_private_urls is not None and not isinstance(allow_private_urls, bool):
            raise TypeError("allow_private_urls must be a bool or None.")
        return cls(
            source=_UrlSource(
                url=validated,
                timeout=resolved_timeout,
                headers=clean_headers,
                allow_private_urls=allow_private_urls,
            )
        )

    @classmethod
    def from_upload(cls, file: UploadedFile) -> Image:
        """
        Create a lazy ``Image`` instance backed by an ``UploadedFile``.

        The upload stream must remain open until first materialization, after which the
        loaded bytes are cached on the source so derived branches remain usable even if
        ``file`` is subsequently closed.
        """
        if getattr(type(file), "_is_swiftpy_uploaded_file", False) is not True:
            raise TypeError(
                f"Image.from_upload() expected UploadedFile, got {type(file).__name__}."
            )
        if file.is_closed:
            raise ImageSourceError("Uploaded image file has already been closed.")
        return cls(source=_UploadSource(file))

    @classmethod
    def from_storage(cls, path: str, disk: str | None = None) -> Image:
        """Create a lazy ``Image`` instance backed by a configured storage disk."""
        if not isinstance(path, str):
            raise TypeError(
                f"Image.from_storage() path must be a str, got {type(path).__name__}."
            )
        if not path.strip():
            raise ImageSourceError("Storage image path must not be empty.")
        if disk is not None and (not isinstance(disk, str) or not disk.strip()):
            raise ValueError("Storage disk name must be a non-empty string or None.")
        clean_path = normalize_storage_path(path)
        if not clean_path:
            raise ImageSourceError("Storage image path must not be empty.")
        return cls(
            source=_StorageSource(
                path=clean_path,
                disk_name=disk.strip() if disk is not None else None,
                disk_instance=None,
            )
        )

    @classmethod
    def from_disk(cls, disk: StorageDisk, path: str) -> Image:
        """Create a lazy ``Image`` instance bound to a specific ``StorageDisk`` instance."""
        if not isinstance(path, str):
            raise TypeError(
                f"disk.image() path must be a str, got {type(path).__name__}."
            )
        if not path.strip():
            raise ImageSourceError("Storage image path must not be empty.")
        clean_path = normalize_storage_path(path)
        if not clean_path:
            raise ImageSourceError("Storage image path must not be empty.")
        return cls(
            source=_StorageSource(
                path=clean_path,
                disk_name=disk.name,
                disk_instance=disk,
            )
        )

    def file(self) -> UploadedFile | None:
        """Return the originating ``UploadedFile`` if created from an upload, else ``None``."""
        return _extract_upload_source(self)

    @overload
    def resize(self, width: int, height: int) -> Image: ...

    @overload
    def resize(self, *, width: int) -> Image: ...

    @overload
    def resize(self, *, height: int) -> Image: ...

    @overload
    def resize(
        self, width: int | None = None, height: int | None = None
    ) -> Image: ...

    def resize(
        self,
        width: int | None = None,
        height: int | None = None,
    ) -> Image:
        """Resize the image to explicit dimensions or proportionally when one side is omitted."""
        if width is None and height is None:
            raise ValueError("resize() requires at least one of width or height.")
        w = validate_positive_int(width, label="width") if width is not None else None
        h = validate_positive_int(height, label="height") if height is not None else None
        return self._with_op(ResizeOp(width=w, height=h))

    @overload
    def scale(self, width: int, height: int) -> Image: ...

    @overload
    def scale(self, *, width: int) -> Image: ...

    @overload
    def scale(self, *, height: int) -> Image: ...

    @overload
    def scale(
        self, width: int | None = None, height: int | None = None
    ) -> Image: ...

    def scale(
        self,
        width: int | None = None,
        height: int | None = None,
    ) -> Image:
        """Proportionally scale the image down within bounds without ever upscaling."""
        if width is None and height is None:
            raise ValueError("scale() requires at least one of width or height.")
        w = validate_positive_int(width, label="width") if width is not None else None
        h = validate_positive_int(height, label="height") if height is not None else None
        return self._with_op(ScaleOp(width=w, height=h))

    def cover(self, width: int, height: int) -> Image:
        """Resize and center-crop the image to completely cover ``(width, height)``."""
        w = validate_positive_int(width, label="width")
        h = validate_positive_int(height, label="height")
        return self._with_op(CoverOp(width=w, height=h))

    def contain(
        self,
        width: int,
        height: int,
        background: str | None = None,
    ) -> Image:
        """Fit the image inside ``(width, height)`` and fill remaining canvas space."""
        w = validate_positive_int(width, label="width")
        h = validate_positive_int(height, label="height")
        parsed_bg = parse_background_color(background)
        return self._with_op(ContainOp(width=w, height=h, background=parsed_bg))

    def crop(
        self,
        width: int,
        height: int,
        x: int = 0,
        y: int = 0,
    ) -> Image:
        """Crop a ``(width, height)`` rectangle starting at ``(x, y)``."""
        w = validate_positive_int(width, label="width")
        h = validate_positive_int(height, label="height")
        pos_x = validate_non_negative_int(x, label="x")
        pos_y = validate_non_negative_int(y, label="y")
        return self._with_op(CropOp(width=w, height=h, x=pos_x, y=pos_y))

    def orient(self) -> Image:
        """Rotate or transpose the image according to EXIF orientation metadata."""
        return self._with_op(OrientOp())

    def rotate(
        self,
        angle: float,
        background: str | None = None,
    ) -> Image:
        """
        Rotate the image clockwise by ``angle`` degrees (normalized modulo ``360``).

        Negative angles rotate counter-clockwise. Arbitrary non-90-degree angles expand the
        canvas and fill exposed corners with ``background`` (transparent by default).
        """
        deg = validate_finite_number(angle, label="angle")
        parsed_bg = parse_background_color(background)
        return self._with_op(RotateOp(angle=deg, background=parsed_bg))

    def blur(self, amount: float = 5) -> Image:
        """Apply Gaussian blur (``0..100``)."""
        strength = validate_amount_0_100(amount, label="blur amount")
        return self._with_op(BlurOp(amount=strength))

    def grayscale(self) -> Image:
        """Convert the image to grayscale while preserving alpha transparency if present."""
        return self._with_op(GrayscaleOp())

    def sharpen(self, amount: float = 10) -> Image:
        """Apply sharpening filter (``0..100``)."""
        strength = validate_amount_0_100(amount, label="sharpen amount")
        return self._with_op(SharpenOp(amount=strength))

    def flip_vertically(self) -> Image:
        """Flip the image vertically (top to bottom)."""
        return self._with_op(FlipOp(axis="vertical"))

    def flip_horizontally(self) -> Image:
        """Flip the image horizontally (left to right)."""
        return self._with_op(FlipOp(axis="horizontal"))

    @overload
    def when(
        self,
        condition: Callable[[Image], Any],
        callback: Callable[[Image], Image | None],
        default: Callable[[Image], Image | None] | None = None,
    ) -> Image: ...

    @overload
    def when[TCond](
        self,
        condition: Callable[[Image], TCond],
        callback: Callable[[Image], Image | None]
        | Callable[[Image, TCond], Image | None],
        default: Callable[[Image], Image | None]
        | Callable[[Image, TCond], Image | None]
        | None = None,
    ) -> Image: ...

    @overload
    def when(
        self,
        condition: object,
        callback: Callable[[Image], Image | None],
        default: Callable[[Image], Image | None] | None = None,
    ) -> Image: ...

    @overload
    def when[TCond](
        self,
        condition: TCond,
        callback: Callable[[Image], Image | None]
        | Callable[[Image, TCond], Image | None],
        default: Callable[[Image], Image | None]
        | Callable[[Image, TCond], Image | None]
        | None = None,
    ) -> Image: ...

    def when(
        self,
        condition: Any,
        callback: Callable[..., Image | None],
        default: Callable[..., Image | None] | None = None,
    ) -> Image:
        """Conditionally apply ``callback`` when ``condition`` is truthy (or ``default`` otherwise)."""
        return self._apply_conditional(
            condition,
            callback,
            default,
            invert=False,
            context="when()",
        )

    @overload
    def unless(
        self,
        condition: Callable[[Image], Any],
        callback: Callable[[Image], Image | None],
        default: Callable[[Image], Image | None] | None = None,
    ) -> Image: ...

    @overload
    def unless[TCond](
        self,
        condition: Callable[[Image], TCond],
        callback: Callable[[Image], Image | None]
        | Callable[[Image, TCond], Image | None],
        default: Callable[[Image], Image | None]
        | Callable[[Image, TCond], Image | None]
        | None = None,
    ) -> Image: ...

    @overload
    def unless(
        self,
        condition: object,
        callback: Callable[[Image], Image | None],
        default: Callable[[Image], Image | None] | None = None,
    ) -> Image: ...

    @overload
    def unless[TCond](
        self,
        condition: TCond,
        callback: Callable[[Image], Image | None]
        | Callable[[Image, TCond], Image | None],
        default: Callable[[Image], Image | None]
        | Callable[[Image, TCond], Image | None]
        | None = None,
    ) -> Image: ...

    def unless(
        self,
        condition: Any,
        callback: Callable[..., Image | None],
        default: Callable[..., Image | None] | None = None,
    ) -> Image:
        """Conditionally apply ``callback`` when ``condition`` is falsy (or ``default`` otherwise)."""
        return self._apply_conditional(
            condition,
            callback,
            default,
            invert=True,
            context="unless()",
        )

    def _apply_conditional(
        self,
        condition: Any,
        callback: Callable[..., Image | None],
        default: Callable[..., Image | None] | None,
        *,
        invert: bool,
        context: str,
    ) -> Image:
        if not callable(callback):
            raise TypeError(
                f"{context} callback must be callable, got {type(callback).__name__}."
            )
        if default is not None and not callable(default):
            raise TypeError(
                f"{context} default callback must be callable, got {type(default).__name__}."
            )
        if callable(condition):
            resolved = condition(self)
            _reject_awaitable_sync_result(resolved, context=f"{context} condition")
        else:
            resolved = condition

        take_callback = (not resolved) if invert else bool(resolved)
        branch = callback if take_callback else default
        if branch is None:
            return self

        result = (
            branch(self, resolved) if _accepts_two_args(branch) else branch(self)
        )
        _reject_awaitable_sync_result(result, context=context)
        if result is None:
            return self
        if not isinstance(result, Image):
            raise TypeError(
                f"{context} callback must return an Image or None, got {type(result).__name__}."
            )
        return result

    def to_webp(self) -> Image:
        """Encode output as WebP."""
        return self._with_output(
            target_format=normalize_format("webp"),
            keep_format=False,
        )

    def to_jpg(self) -> Image:
        """Encode output as JPEG."""
        return self._with_output(
            target_format=normalize_format("jpg"),
            keep_format=False,
        )

    def to_jpeg(self) -> Image:
        """Encode output as JPEG (alias for ``to_jpg()``)."""
        return self.to_jpg()

    def to_png(self) -> Image:
        """Encode output as PNG."""
        return self._with_output(
            target_format=normalize_format("png"),
            keep_format=False,
        )

    def to_gif(self) -> Image:
        """Encode output as GIF."""
        return self._with_output(
            target_format=normalize_format("gif"),
            keep_format=False,
        )

    def to_avif(self) -> Image:
        """Encode output as AVIF."""
        return self._with_output(
            target_format=normalize_format("avif"),
            keep_format=False,
        )

    def to_bmp(self) -> Image:
        """Encode output as BMP."""
        return self._with_output(
            target_format=normalize_format("bmp"),
            keep_format=False,
        )

    def quality(self, quality: int) -> Image:
        """Set output encoding quality (clamped between ``1`` and ``100``)."""
        return self._with_output(
            quality=clamp_quality(quality),
            keep_quality=False,
        )

    def optimize(self, format: str = "webp", quality: int = 70) -> Image:
        """Convert to ``format`` and set ``quality`` in a single fluent call."""
        spec = normalize_format(format)
        clamped = clamp_quality(quality)
        return self._with_output(
            target_format=spec,
            quality=clamped,
            keep_format=False,
            keep_quality=False,
        )

    async def _ensure_rendered(self) -> EncodedImageResult:
        if self._rendered is not None:
            return self._rendered
        if self._render_lock is None:
            self._render_lock = asyncio.Lock()

        async with self._render_lock:
            if self._rendered is not None:
                return self._rendered
            manager = ImageManager.get_instance()
            raw_bytes = await self._source.load_bytes(manager=manager)
            driver = manager.driver()
            rendered = await asyncio.to_thread(
                driver.process,
                raw_bytes,
                operations=self._operations,
                target_format=self._target_format,
                quality=self._quality,
                default_quality=manager.default_quality,
                max_pixels=manager.max_pixels,
                max_dimension=manager.max_dimension,
            )
            self._rendered = rendered
            return rendered

    @staticmethod
    def _format_data_uri(rendered: EncodedImageResult) -> str:
        encoded = base64.b64encode(rendered.data).decode("ascii")
        return f"data:{rendered.mime_type};base64,{encoded}"

    async def encode(self) -> Image:
        """Materialize and cache the processed image, returning ``self``."""
        await self._ensure_rendered()
        return self

    async def to_bytes(self) -> bytes:
        """Execute the pipeline and return encoded image bytes."""
        rendered = await self._ensure_rendered()
        return rendered.data

    async def to_base64(self) -> str:
        """Execute the pipeline and return a Base64-encoded string."""
        rendered = await self._ensure_rendered()
        return base64.b64encode(rendered.data).decode("ascii")

    async def to_data_uri(self) -> str:
        """Execute the pipeline and return an RFC 2397 ``data:`` URI."""
        rendered = await self._ensure_rendered()
        return self._format_data_uri(rendered)

    def __str__(self) -> str:
        if self._rendered is not None:
            return self._format_data_uri(self._rendered)
        try:
            asyncio.get_running_loop()
        except RuntimeError:
            return asyncio.run(self.to_data_uri())
        raise RuntimeError(
            "Cannot synchronously render an unmaterialized Image inside a running event loop; "
            "await image.to_data_uri() or await image.encode() first."
        )

    async def mime_type(self) -> str:
        """Return the MIME type of the processed image."""
        return (await self._ensure_rendered()).mime_type

    async def extension(self) -> str:
        """Return the file extension of the processed image."""
        return (await self._ensure_rendered()).extension

    async def dimensions(self) -> tuple[int, int]:
        """Return ``(width, height)`` of the processed image."""
        rendered = await self._ensure_rendered()
        return (rendered.width, rendered.height)

    async def width(self) -> int:
        """Return the width in pixels of the processed image."""
        return (await self._ensure_rendered()).width

    async def height(self) -> int:
        """Return the height in pixels of the processed image."""
        return (await self._ensure_rendered()).height

    async def dominant_color(self) -> str:
        """Return the dominant hex color (``#rrggbb``) of the processed image."""
        if self._dominant_color_cache is not None:
            return self._dominant_color_cache
        rendered = await self._ensure_rendered()
        if self._render_lock is None:
            self._render_lock = asyncio.Lock()
        async with self._render_lock:
            if self._dominant_color_cache is not None:
                return self._dominant_color_cache
            manager = ImageManager.get_instance()
            driver = manager.driver()
            hex_color = await asyncio.to_thread(
                driver.extract_dominant_color,
                rendered.data,
                max_pixels=manager.max_pixels,
            )
            self._dominant_color_cache = hex_color
            return hex_color

    async def _store_bytes(
        self,
        *,
        directory: str,
        filename: str | None,
        disk: str | None,
        visibility: str | None,
    ) -> str | Literal[False]:
        if not isinstance(directory, str):
            raise TypeError(
                f"Storage path must be a str, got {type(directory).__name__}."
            )
        clean_dir = normalize_storage_path(directory) if directory else ""

        clean_name: str | None = None
        if filename is not None:
            if not isinstance(filename, str) or not filename.strip():
                raise ValueError("Stored image filename must be a non-empty string.")
            clean_name = normalize_storage_path(filename)
            if not clean_name:
                raise ValueError("Stored image filename must not be empty.")

        normalized_visibility: str | None = None
        if visibility is not None:
            if not isinstance(visibility, str):
                raise TypeError(
                    f"Storage visibility must be a str or None, got {type(visibility).__name__}."
                )
            lowered_vis = visibility.strip().lower()
            if lowered_vis not in valid_visibility_values():
                raise ValueError(
                    f"Invalid storage visibility {visibility!r}; expected one of {sorted(valid_visibility_values())}."
                )
            normalized_visibility = lowered_vis

        rendered = await self._ensure_rendered()
        final_name = (
            clean_name
            if clean_name is not None
            else generate_storage_name(rendered.extension)
        )
        target_path = f"{clean_dir}/{final_name}" if clean_dir else final_name
        target_disk = resolve_disk(disk)
        traversal_err_cls = traversal_error_type()

        try:
            await target_disk.put(
                target_path, rendered.data, visibility=normalized_visibility
            )
            return target_path
        except asyncio.CancelledError:
            raise
        except Exception as exc:
            if isinstance(exc, (ConfigurationError, traversal_err_cls)):
                raise
            logger.warning(
                "Failed to store processed image at %r on disk %r: %s",
                target_path,
                target_disk.name,
                exc,
            )
            return False

    async def store(
        self,
        path: str = "",
        disk: str | None = None,
        *,
        visibility: str | None = None,
    ) -> str | Literal[False]:
        """Store the processed image with a generated unique filename, returning the path or ``False``."""
        return await self._store_bytes(
            directory=path,
            filename=None,
            disk=disk,
            visibility=visibility,
        )

    async def store_as(
        self,
        path: str,
        name: str,
        disk: str | None = None,
        *,
        visibility: str | None = None,
    ) -> str | Literal[False]:
        """Store the processed image under an explicit filename, returning the path or ``False``."""
        return await self._store_bytes(
            directory=path,
            filename=name,
            disk=disk,
            visibility=visibility,
        )

    async def store_publicly(
        self,
        path: str = "",
        disk: str | None = None,
    ) -> str | Literal[False]:
        """Store the processed image with public visibility and a unique filename."""
        return await self._store_bytes(
            directory=path,
            filename=None,
            disk=disk,
            visibility=public_visibility_value(),
        )

    async def store_publicly_as(
        self,
        path: str,
        name: str,
        disk: str | None = None,
    ) -> str | Literal[False]:
        """Store the processed image with public visibility under an explicit filename."""
        return await self._store_bytes(
            directory=path,
            filename=name,
            disk=disk,
            visibility=public_visibility_value(),
        )

    def __repr__(self) -> str:
        fmt = self._target_format.canonical if self._target_format else "original"
        return (
            f"Image(ops={len(self._operations)}, format={fmt!r}, "
            f"quality={self._quality!r}, cached={self._rendered is not None})"
        )


__all__ = ["Image"]
