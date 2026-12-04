from __future__ import annotations

import base64
from datetime import UTC, datetime
from decimal import Decimal
from typing import Any

import pytest

from swiftpy import (
    Application,
    DecryptException,
    decrypt,
    encrypt,
    helpers,
    support,
)
from swiftpy.core import container as container_module
from swiftpy.core.config import Config, ConfigurationError
from swiftpy.helpers import helper as helper_module
from swiftpy.support import crypt as crypt_module

_KEY_A = "base64:" + base64.b64encode(b"A" * 32).decode("ascii")
_KEY_B = "base64:" + base64.b64encode(b"B" * 32).decode("ascii")
_RAW_KEY = "raw-secret-application-key-32bytes-ok!"


class _ReduceProbe:
    reconstructed = False

    def __reduce__(self) -> tuple[Any, ...]:
        type(self).reconstructed = True
        return (object, ())


def test_crypt_helper_exports_identity() -> None:
    assert DecryptException is crypt_module.DecryptException
    assert encrypt is crypt_module.encrypt
    assert decrypt is crypt_module.decrypt
    assert support.DecryptException is crypt_module.DecryptException
    assert support.encrypt is crypt_module.encrypt
    assert support.decrypt is crypt_module.decrypt
    assert helpers.DecryptException is crypt_module.DecryptException
    assert helpers.encrypt is crypt_module.encrypt
    assert helpers.decrypt is crypt_module.decrypt
    assert helper_module.DecryptException is crypt_module.DecryptException
    assert helper_module.encrypt is crypt_module.encrypt
    assert helper_module.decrypt is crypt_module.decrypt


def test_encrypt_decrypt_round_trips_and_unique_nonces() -> None:
    Application(
        auto_discover_providers=False,
        config={"app": {"key": _KEY_A, "cipher": "AES-256-GCM"}},
    )

    for sample in (
        "my-secret-value",
        "unicode-✓-日本語",
        {"user_id": 42, "roles": ["admin", "editor"], "active": True},
        [1, 2.5, None, False, "ok"],
        123456,
        None,
    ):
        token = encrypt(sample)
        assert token.startswith("v1.")
        assert decrypt(token) == sample

    # Unique random nonces produce distinct ciphertexts for identical plaintexts
    t1 = encrypt("same-secret")
    t2 = encrypt("same-secret")
    assert t1 != t2
    assert decrypt(t1) == "same-secret"
    assert decrypt(t2) == "same-secret"

    # Raw (unserialized) string mode
    raw_token = encrypt('{"raw":true}', serialize=False)
    assert decrypt(raw_token, serialize=False) == '{"raw":true}'

    # Raw 32+ byte non-base64 key
    Application(
        auto_discover_providers=False,
        config={"app": {"key": _RAW_KEY, "cipher": "AES-256-GCM"}},
    )
    tok = encrypt("raw-key-works")
    assert decrypt(tok) == "raw-key-works"


def test_encrypt_decrypt_key_rotation_with_previous_keys(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    Application(
        auto_discover_providers=False,
        config={"app": {"key": _KEY_A, "cipher": "AES-256-GCM"}},
    )
    old_token = encrypt({"rotated": True})

    # Rotate to _KEY_B with _KEY_A in app.previous_keys
    Application(
        auto_discover_providers=False,
        config={
            "app": {
                "key": _KEY_B,
                "previous_keys": [_KEY_A],
                "cipher": "AES-256-GCM",
            }
        },
    )
    assert decrypt(old_token) == {"rotated": True}

    new_token = encrypt({"rotated": "new"})
    assert decrypt(new_token) == {"rotated": "new"}

    # Env fallback APP_PREVIOUS_KEYS when app.previous_keys is not declared
    monkeypatch.setenv("APP_PREVIOUS_KEYS", _KEY_A)
    Application(
        auto_discover_providers=False,
        config={"app": {"key": _KEY_B, "cipher": "AES-256-GCM"}},
    )
    assert decrypt(old_token) == {"rotated": True}

    # Malformed previous key must not break active-key decryption (lazy rotation lookup)
    Application(
        auto_discover_providers=False,
        config={
            "app": {
                "key": _KEY_B,
                "previous_keys": ["too-short"],
                "cipher": "AES-256-GCM",
            }
        },
    )
    active_tok = encrypt({"active": "ok"})
    assert decrypt(active_tok) == {"active": "ok"}


def test_decrypt_rejects_tampering_truncation_wrong_key_and_garbage() -> None:
    Application(
        auto_discover_providers=False,
        config={"app": {"key": _KEY_A, "cipher": "AES-256-GCM"}},
    )
    valid_token = encrypt("secret")
    b64_body = valid_token[3:]
    raw_bytes = bytearray(base64.urlsafe_b64decode(b64_body))

    # Flip bit in ciphertext/tag
    tampered = bytearray(raw_bytes)
    tampered[-1] ^= 0x01
    tampered_token = "v1." + base64.urlsafe_b64encode(bytes(tampered)).decode("ascii")

    # Flip bit in nonce
    tampered_nonce = bytearray(raw_bytes)
    tampered_nonce[0] ^= 0x01
    tampered_nonce_token = "v1." + base64.urlsafe_b64encode(bytes(tampered_nonce)).decode("ascii")

    # Truncated
    truncated_token = "v1." + base64.urlsafe_b64encode(bytes(raw_bytes[:20])).decode("ascii")

    # Non-canonical base64 padding bits for both '=' and '==' endings
    non_canonical_payload = encrypt("ab")  # 12 + 4 + 16 = 32 bytes -> 1 '=' padding char
    nc_b64 = non_canonical_payload[3:]
    assert nc_b64.endswith("=") and not nc_b64.endswith("==")
    b64_alphabet = "ABCDEFGHIJKLMNOPQRSTUVWXYZabcdefghijklmnopqrstuvwxyz0123456789-_"
    idx = b64_alphabet.index(nc_b64[-2])
    nc_char = b64_alphabet[idx ^ 0x01]
    non_canonical = "v1." + nc_b64[:-2] + nc_char + "="

    non_canonical_2 = encrypt("a")  # 12 + 3 + 16 = 31 bytes -> 2 '==' padding chars
    nc2_b64 = non_canonical_2[3:]
    assert nc2_b64.endswith("==")
    idx2 = b64_alphabet.index(nc2_b64[-3])
    nc2_char = b64_alphabet[idx2 ^ 0x01]
    non_canonical_double = "v1." + nc2_b64[:-3] + nc2_char + "=="

    # Cross-mode substitution blocked by AAD domain separation (raw <-> json)
    raw_json_token = encrypt('{"admin":true}', serialize=False)
    structured_token = encrypt({"admin": True}, serialize=True)

    # Raw string token decrypted with serialize=True when content is not valid JSON
    not_json_token = encrypt("not valid json {", serialize=False)

    # Oversized token string
    oversize_token = "v1." + ("A" * 2_000_000)

    for bad_token in (
        "",
        "v2." + b64_body,
        b64_body,
        "v1.not!valid!base64",
        f"v1.{b64_body} ",
        tampered_token,
        tampered_nonce_token,
        truncated_token,
        non_canonical,
        non_canonical_double,
        raw_json_token,
        not_json_token,
        oversize_token,
    ):
        with pytest.raises(DecryptException, match="^The payload is invalid\\.$"):
            decrypt(bad_token)

    with pytest.raises(DecryptException, match="^The payload is invalid\\.$"):
        decrypt(structured_token, serialize=False)

    # Wrong active key (without previous_keys)
    Application(
        auto_discover_providers=False,
        config={"app": {"key": _KEY_B, "cipher": "AES-256-GCM"}},
    )
    with pytest.raises(DecryptException, match="^The payload is invalid\\.$"):
        decrypt(valid_token)


def test_crypt_configuration_and_input_validation(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    # Missing APP_KEY
    Application(
        auto_discover_providers=False,
        config={"app": {"key": "", "cipher": "AES-256-GCM"}},
    )
    with pytest.raises(ConfigurationError):
        encrypt("hello")
    with pytest.raises(ConfigurationError):
        decrypt("v1.AAAA")

    # Too short APP_KEY (< 32 bytes)
    Application(
        auto_discover_providers=False,
        config={"app": {"key": "short-key", "cipher": "AES-256-GCM"}},
    )
    with pytest.raises(ConfigurationError):
        encrypt("hello")

    # Unsupported cipher
    Application(
        auto_discover_providers=False,
        config={"app": {"key": _KEY_A, "cipher": "AES-128-CBC"}},
    )
    with pytest.raises(ConfigurationError):
        encrypt("hello")
    with pytest.raises(ConfigurationError):
        decrypt("v1.AAAA")

    # Input type & payload size checks: unsupported Python objects cannot be serialized
    Application(
        auto_discover_providers=False,
        config={"app": {"key": _KEY_A, "cipher": "AES-256-GCM"}},
    )
    _ReduceProbe.reconstructed = False
    non_json_objects: tuple[Any, ...] = (
        object(),
        _ReduceProbe(),
        lambda: 1,
        {1, 2},
        b"raw-bytes",
        Decimal("1.25"),
        datetime(2026, 12, 4, tzinfo=UTC),
    )
    for unsupported in non_json_objects:
        with pytest.raises(TypeError):
            encrypt(unsupported)
    assert not _ReduceProbe.reconstructed

    # Even valid authenticated string payloads that are not JSON cannot reconstruct objects
    pseudo_pickle_text = "cbuiltins\neval\n(Vprint('pwn')\ntR."
    raw_secret_token = encrypt(pseudo_pickle_text, serialize=False)
    with pytest.raises(DecryptException, match="^The payload is invalid\\.$"):
        decrypt(raw_secret_token, serialize=True)

    with pytest.raises(ValueError):
        encrypt(float("nan"))
    with pytest.raises(TypeError):
        encrypt({"a": 1}, serialize=False)
    bad_payload: Any = 123
    with pytest.raises(TypeError):
        decrypt(bad_payload)
    with pytest.raises(ValueError):
        encrypt("x" * (1024 * 1024 + 1), serialize=False)

    # Unbootstrapped container does not read or initialize global Config._instance
    monkeypatch.delenv("APP_KEY", raising=False)
    prev_cfg = Config._instance
    prev_fallback = container_module._container_fallback
    Config._instance = Config({"app": {"key": _KEY_A, "cipher": "AES-256-GCM"}})
    container_module._container_fallback = None
    tok_ctx = container_module._container_var.set(None)
    try:
        with pytest.raises(ConfigurationError):
            encrypt("should-not-use-global-config-instance")
    finally:
        container_module._container_var.reset(tok_ctx)
        container_module._container_fallback = prev_fallback
        Config._instance = prev_cfg
