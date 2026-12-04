"""
SwiftPY Support Utilities.

Cross-cutting helper functions and configuration resolvers.
"""

from __future__ import annotations

from swiftpy.support.arr import Arr
from swiftpy.support.crypt import DecryptException, decrypt, encrypt
from swiftpy.support.dates import now, today
from swiftpy.support.debug import DumpAndDie, dd, dump
from swiftpy.support.flow import once, retry, throw_if, throw_unless
from swiftpy.support.hashing import (
    DEFAULT_BCRYPT_ROUNDS,
    MAX_BCRYPT_ROUNDS,
    MIN_BCRYPT_ROUNDS,
    Hash,
    hash_password,
    hash_password_async,
    prepare_bcrypt_secret,
    verify_password,
    verify_password_async,
)
from swiftpy.support.number import Number
from swiftpy.support.redis_config import build_redis_url, resolve_redis_params
from swiftpy.support.strings import pluralize, snake_case
from swiftpy.support.values import atap, blank, filled, literal, tap

__all__ = [
    "DEFAULT_BCRYPT_ROUNDS",
    "MAX_BCRYPT_ROUNDS",
    "MIN_BCRYPT_ROUNDS",
    "Arr",
    "DecryptException",
    "DumpAndDie",
    "Hash",
    "Number",
    "atap",
    "blank",
    "build_redis_url",
    "dd",
    "decrypt",
    "dump",
    "encrypt",
    "filled",
    "hash_password",
    "hash_password_async",
    "literal",
    "now",
    "once",
    "pluralize",
    "prepare_bcrypt_secret",
    "resolve_redis_params",
    "retry",
    "snake_case",
    "tap",
    "throw_if",
    "throw_unless",
    "today",
    "verify_password",
    "verify_password_async",
]
