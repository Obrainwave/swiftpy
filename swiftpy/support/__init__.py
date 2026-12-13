"""
SwiftPY Support Utilities.

Cross-cutting helper functions and configuration resolvers.
"""

from __future__ import annotations

from swiftpy.support.arr import Arr
from swiftpy.support.benchmark import Benchmark
from swiftpy.support.crypt import DecryptException, decrypt, encrypt
from swiftpy.support.dates import now, today
from swiftpy.support.debug import DumpAndDie, dd, dump
from swiftpy.support.defer import DeferredCallback, defer, deferred_scope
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
from swiftpy.support.html import HtmlString, e
from swiftpy.support.lottery import Lottery, LotteryFake, LotteryResultFactory
from swiftpy.support.number import Number
from swiftpy.support.redis_config import build_redis_url, resolve_redis_params
from swiftpy.support.sleep import Sleep, SleepFake
from swiftpy.support.stringable import Stringable
from swiftpy.support.strings import (
    Str,
    class_basename,
    pluralize,
    re_replace_array,
    singularize,
    snake_case,
    string,
)
from swiftpy.support.timebox import Timebox
from swiftpy.support.uri import Uri
from swiftpy.support.values import (
    atap,
    atransform,
    blank,
    filled,
    literal,
    tap,
    transform,
)

__all__ = [
    "DEFAULT_BCRYPT_ROUNDS",
    "MAX_BCRYPT_ROUNDS",
    "MIN_BCRYPT_ROUNDS",
    "Arr",
    "Benchmark",
    "DecryptException",
    "DeferredCallback",
    "DumpAndDie",
    "Hash",
    "HtmlString",
    "Lottery",
    "LotteryFake",
    "LotteryResultFactory",
    "Number",
    "Sleep",
    "SleepFake",
    "Str",
    "Stringable",
    "Timebox",
    "Uri",
    "atap",
    "atransform",
    "blank",
    "build_redis_url",
    "class_basename",
    "dd",
    "decrypt",
    "defer",
    "deferred_scope",
    "dump",
    "e",
    "encrypt",
    "filled",
    "hash_password",
    "hash_password_async",
    "literal",
    "now",
    "once",
    "pluralize",
    "prepare_bcrypt_secret",
    "re_replace_array",
    "resolve_redis_params",
    "retry",
    "singularize",
    "snake_case",
    "string",
    "tap",
    "throw_if",
    "throw_unless",
    "today",
    "transform",
    "verify_password",
    "verify_password_async",
]
