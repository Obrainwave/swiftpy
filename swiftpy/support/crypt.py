"""
Authenticated symmetric encryption helpers (AES-256-GCM + HKDF-SHA256) for SwiftPY.
"""

from __future__ import annotations

import base64
import functools
import json
import os
from typing import Any, Final, Literal, overload

from cryptography.exceptions import InvalidTag
from cryptography.hazmat.primitives import hashes
from cryptography.hazmat.primitives.ciphers.aead import AESGCM
from cryptography.hazmat.primitives.kdf.hkdf import HKDF

from swiftpy.core.config import Config, ConfigurationError
from swiftpy.core.container import get_container
from swiftpy.support.keys import (
    resolve_configured_app_key,
    resolve_configured_previous_keys,
    validate_signing_key,
)

_TOKEN_PREFIX: Final[str] = "v1."
_NONCE_BYTES: Final[int] = 12
_TAG_BYTES: Final[int] = 16
_AES_KEY_BYTES: Final[int] = 32
_HKDF_INFO: Final[bytes] = b"swiftpy.crypt.v1"
_AAD_JSON: Final[bytes] = b"swiftpy.crypt.v1:json"
_AAD_RAW: Final[bytes] = b"swiftpy.crypt.v1:raw"
_MAX_PAYLOAD_BYTES: Final[int] = 1024 * 1024
_MAX_TOKEN_CHARS: Final[int] = (
    len(_TOKEN_PREFIX)
    + ((_NONCE_BYTES + _MAX_PAYLOAD_BYTES + _TAG_BYTES + 2) // 3) * 4
)
_SUPPORTED_CIPHER: Final[str] = "AES-256-GCM"


class DecryptException(ValueError):
    """Raised when an encrypted payload cannot be authenticated, decoded, or parsed."""


def _active_config() -> Config | None:
    """Return the active container's Config if bound, else None."""
    try:
        c_inst = get_container()
        if c_inst.has(Config):
            resolved: Config = c_inst.resolve(Config)
            return resolved
    except RuntimeError:
        return None
    return None


def _validate_cipher(cfg: Config | None) -> None:
    if cfg is None:
        return
    if not (cfg.has("app.cipher") or cfg.has("cipher")):
        return
    raw_cipher = cfg.get("app.cipher") if cfg.has("app.cipher") else cfg.get("cipher")
    if raw_cipher is None or raw_cipher == "":
        return
    if not isinstance(raw_cipher, str) or raw_cipher.strip() != _SUPPORTED_CIPHER:
        raise ConfigurationError(
            f"Unsupported encryption cipher {raw_cipher!r}; expected '{_SUPPORTED_CIPHER}'."
        )


@functools.lru_cache(maxsize=64)
def _derive_aesgcm_cached(raw_key: str, purpose: str) -> AESGCM:
    master = validate_signing_key(raw_key, purpose=purpose)
    hkdf = HKDF(
        algorithm=hashes.SHA256(),
        length=_AES_KEY_BYTES,
        salt=None,
        info=_HKDF_INFO,
    )
    return AESGCM(hkdf.derive(master))


def _derive_aesgcm(raw_key: str | None, *, purpose: str) -> AESGCM:
    if raw_key is None or not isinstance(raw_key, str) or not raw_key.strip():
        validate_signing_key(raw_key, purpose=purpose)
        raise ConfigurationError(f"{purpose} is required and must be configured.")
    return _derive_aesgcm_cached(raw_key, purpose)


def _resolve_active_cipher(cfg: Config | None) -> AESGCM:
    _validate_cipher(cfg)
    raw_key = resolve_configured_app_key(cfg, allow_global_fallback=False)
    return _derive_aesgcm(raw_key, purpose="APP_KEY")


def _decode_token_bytes(payload: str) -> bytes:
    if not payload or len(payload) > _MAX_TOKEN_CHARS or not payload.startswith(_TOKEN_PREFIX):
        raise DecryptException("The payload is invalid.")

    encoded = payload[len(_TOKEN_PREFIX) :]
    if not encoded or len(encoded) % 4 != 0 or not encoded.isascii():
        raise DecryptException("The payload is invalid.")

    try:
        raw = base64.b64decode(encoded.encode("ascii"), altchars=b"-_", validate=True)
    except ValueError as exc:
        raise DecryptException("The payload is invalid.") from exc

    if (
        len(raw) < _NONCE_BYTES + _TAG_BYTES
        or len(raw) > _NONCE_BYTES + _MAX_PAYLOAD_BYTES + _TAG_BYTES
    ):
        raise DecryptException("The payload is invalid.")

    # O(1) rejection of non-canonical base64 padding bits on the final quantum
    if (
        encoded.endswith("==")
        and base64.urlsafe_b64encode(raw[-1:]).decode("ascii") != encoded[-4:]
    ) or (
        encoded.endswith("=")
        and not encoded.endswith("==")
        and base64.urlsafe_b64encode(raw[-2:]).decode("ascii") != encoded[-4:]
    ):
        raise DecryptException("The payload is invalid.")

    return raw


def encrypt(value: object, *, serialize: bool = True) -> str:
    """
    Encrypt ``value`` using AES-256-GCM with an HKDF-SHA256 key derived from ``APP_KEY``.
    JSON-serializes ``value`` when ``serialize=True``; requires ``str`` when ``serialize=False``.
    """
    cipher = _resolve_active_cipher(_active_config())

    if serialize:
        try:
            plaintext_text = json.dumps(value, allow_nan=False, separators=(",", ":"))
        except RecursionError as exc:
            raise ValueError("Plaintext value exceeds maximum JSON nesting depth.") from exc
        aad = _AAD_JSON
    else:
        if not isinstance(value, str):
            raise TypeError(
                f"encrypt(..., serialize=False) requires a str value, got {type(value).__name__}"
            )
        plaintext_text = value
        aad = _AAD_RAW

    plaintext = plaintext_text.encode("utf-8")
    if len(plaintext) > _MAX_PAYLOAD_BYTES:
        raise ValueError(
            f"Plaintext payload exceeds maximum size of {_MAX_PAYLOAD_BYTES} bytes."
        )

    nonce = os.urandom(_NONCE_BYTES)
    ct_and_tag = cipher.encrypt(nonce, plaintext, aad)
    encoded = base64.urlsafe_b64encode(nonce + ct_and_tag).decode("ascii")
    return f"{_TOKEN_PREFIX}{encoded}"


@overload
def decrypt(payload: str, *, serialize: Literal[False]) -> str: ...


@overload
def decrypt(payload: str, *, serialize: Literal[True] = True) -> Any: ...


@overload
def decrypt(payload: str, *, serialize: bool) -> Any: ...


def decrypt(payload: str, *, serialize: bool = True) -> Any:
    """
    Verify and decrypt a ``v1.`` AES-256-GCM token produced by ``encrypt()``,
    supporting seamless rotation across ``app.previous_keys``.
    """
    cfg = _active_config()
    primary_cipher = _resolve_active_cipher(cfg)

    if not isinstance(payload, str):
        raise TypeError(f"decrypt() payload must be a str, got {type(payload).__name__}")

    raw = _decode_token_bytes(payload)
    nonce = raw[:_NONCE_BYTES]
    ct_and_tag = raw[_NONCE_BYTES:]
    aad = _AAD_JSON if serialize else _AAD_RAW

    plaintext: bytes | None = None
    try:
        plaintext = primary_cipher.decrypt(nonce, ct_and_tag, aad)
    except InvalidTag:
        for prev_raw in resolve_configured_previous_keys(cfg, allow_global_fallback=False):
            prev_cipher = _derive_aesgcm(prev_raw, purpose="APP_PREVIOUS_KEYS")
            try:
                plaintext = prev_cipher.decrypt(nonce, ct_and_tag, aad)
                break
            except InvalidTag:
                continue

    if plaintext is None:
        raise DecryptException("The payload is invalid.")

    try:
        text = plaintext.decode("utf-8")
    except UnicodeDecodeError as exc:
        raise DecryptException("The payload is invalid.") from exc

    if not serialize:
        return text

    try:
        return json.loads(text)
    except (ValueError, RecursionError) as exc:
        raise DecryptException("The payload is invalid.") from exc


__all__ = [
    "DecryptException",
    "decrypt",
    "encrypt",
]
