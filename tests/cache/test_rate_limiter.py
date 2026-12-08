from __future__ import annotations

import asyncio
import logging
import math
from collections.abc import AsyncGenerator, Generator
from contextlib import asynccontextmanager
from typing import Any

import pytest

from swiftpy import (
    Application,
    Cache,
    CacheDriver,
    Config,
    RateLimiter,
    RateLimiterFake,
    RateLimiterManager,
    rate_limiter,
)
from swiftpy.cache.drivers.memory import MemoryDriver
from swiftpy.console.commands.about import AboutCommand
from swiftpy.core.config import ConfigurationError
from swiftpy.core.container import Container, bind_container
from swiftpy.core.context import Context


@pytest.fixture(autouse=True)
def _reset_rate_limiter_state() -> Generator[None, None, None]:
    RateLimiter.restore()
    RateLimiterManager.set_instance(None)
    Context.clear()
    yield
    RateLimiter.restore()
    RateLimiterManager.set_instance(None)
    Context.clear()


def _make_memory_app(*, limiter: str | None = None) -> tuple[Application, dict[str, float]]:
    clock_state = {"now": 1000.0}

    def fake_clock() -> float:
        return clock_state["now"]

    cfg_dict: dict[str, Any] = {
        "cache": {
            "default": "memory",
            "stores": {
                "memory": {"driver": "memory", "prefix": "app_mem:"},
                "secondary": {"driver": "memory", "prefix": "app_sec:"},
            },
        }
    }
    if limiter is not None:
        cfg_dict["cache"]["limiter"] = limiter

    app = Application(config=cfg_dict, auto_discover_providers=False, auto_discover_packages=False)
    cache_mgr = app.container.resolve(Cache)
    cache_mgr.extend("memory", lambda: MemoryDriver(prefix="app_mem:", clock=fake_clock))
    cache_mgr.extend("secondary", lambda: MemoryDriver(prefix="app_sec:", clock=fake_clock))
    app.container.instance(
        RateLimiterManager,
        RateLimiterManager(cache=cache_mgr, config=app.config, clock=fake_clock),
    )
    return app, clock_state


async def test_rate_limiter_attempt_sync_async_and_custom_decay() -> None:
    app, clock = _make_memory_app()

    with bind_container(app.container):
        calls = 0

        def send_message() -> None:
            nonlocal calls
            calls += 1

        # First 5 attempts succeed and return True when callback returns None
        for idx in range(5):
            executed = await RateLimiter.attempt("send-message:1", 5, send_message)
            assert executed is True
            assert await RateLimiter.attempts("send-message:1") == idx + 1

        # 6th attempt is throttled and does not run callback
        blocked = await RateLimiter.attempt("send-message:1", 5, send_message)
        assert blocked is False
        assert calls == 5
        assert await RateLimiter.too_many_attempts("send-message:1", 5) is True
        assert await RateLimiter.remaining("send-message:1", 5) == 0

        # Async callback returning explicit value (including falsy values like 0, "", [])
        async def return_zero() -> int:
            return 0

        assert await RateLimiter.attempt("falsy-val:1", 3, return_zero, decay_seconds=120) == 0
        assert await RateLimiter.attempt("falsy-val:1", 3, lambda: "", decay_seconds=120) == ""
        assert await RateLimiter.attempt("falsy-val:1", 3, list, decay_seconds=120) == []
        assert await RateLimiter.attempt("falsy-val:1", 3, lambda: "nope", decay_seconds=120) is False

        # Custom decay window (120 seconds)
        clock["now"] += 61.0
        assert await RateLimiter.available_in("send-message:1") == 0
        assert await RateLimiter.attempt("send-message:1", 5, send_message) is True
        assert await RateLimiter.available_in("falsy-val:1") == 59

        clock["now"] += 59.0
        assert await RateLimiter.available_in("falsy-val:1") == 0
        assert await RateLimiter.attempt("falsy-val:1", 3, lambda: "ok", decay_seconds=120) == "ok"


async def test_rate_limiter_attempt_exception_keeps_count_and_allows_manual_refund() -> None:
    app, _ = _make_memory_app()

    with bind_container(app.container):
        def failing() -> None:
            raise RuntimeError("boom")

        with pytest.raises(RuntimeError, match="boom"):
            await RateLimiter.attempt("op:1", 2, failing)

        assert await RateLimiter.attempts("op:1") == 1
        assert await RateLimiter.remaining("op:1", 2) == 1

        assert await RateLimiter.decrement("op:1") == 0
        assert await RateLimiter.attempts("op:1") == 0
        assert await RateLimiter.available_in("op:1") == 0


async def test_rate_limiter_manual_increment_remaining_available_in_and_clear() -> None:
    app, clock = _make_memory_app()

    with bind_container(app.container):
        key = "send-message:42"
        assert await RateLimiter.too_many_attempts(key, 5) is False
        assert await RateLimiter.remaining(key, 5) == 5
        assert await RateLimiter.retries_left(key, 5) == 5
        assert await RateLimiter.available_in(key) == 0

        # Custom increment amount
        assert await RateLimiter.increment(key, amount=3) == 3
        assert await RateLimiter.remaining(key, 5) == 2
        assert await RateLimiter.hit(key) == 4
        assert await RateLimiter.increment(key) == 5
        assert await RateLimiter.too_many_attempts(key, 5) is True
        assert await RateLimiter.remaining(key, 5) == 0
        assert await RateLimiter.available_in(key) == 60

        # Partial second remaining rounds up via math.ceil
        clock["now"] += 15.2
        assert await RateLimiter.available_in(key) == 45

        # Decrement clamps at zero and resets window on zero
        assert await RateLimiter.decrement(key, amount=2) == 3
        assert await RateLimiter.remaining(key, 5) == 2
        assert await RateLimiter.decrement(key, amount=10) == 0
        assert await RateLimiter.attempts(key) == 0
        assert await RateLimiter.available_in(key) == 0

        # Increment past limit and clear()
        assert await RateLimiter.increment(key, amount=6) == 6
        assert await RateLimiter.too_many_attempts(key, 5) is True
        await RateLimiter.clear(key)
        assert await RateLimiter.attempts(key) == 0
        assert await RateLimiter.remaining(key, 5) == 5
        assert await RateLimiter.available_in(key) == 0
        assert await RateLimiter.reset_attempts(key) is False


async def test_rate_limiter_store_config_and_namespace_isolation() -> None:
    # cache.default is "redis" (not running), while cache.limiter selects "memory"
    cfg = Config(
        {
            "cache": {
                "default": "redis",
                "limiter": "memory",
                "stores": {
                    "memory": {"driver": "memory", "prefix": "shared:"},
                    "alt": {"driver": "memory", "prefix": "alt:"},
                    "redis": {"driver": "redis", "host": "127.0.0.1", "port": 1},
                },
            }
        }
    )
    app = Application(config=cfg, auto_discover_providers=False, auto_discover_packages=False)

    with bind_container(app.container):
        cache_mgr = app.container.resolve(Cache)
        # Regular cache entries and rate limiter keys under same user key never collide
        await cache_mgr.driver("memory").set("send-message:1", {"payload": "cached"}, ttl=60)
        assert await RateLimiter.attempt("send-message:1", 2, lambda: "ok") == "ok"
        assert await cache_mgr.driver("memory").get("send-message:1") == {"payload": "cached"}
        assert await RateLimiter.attempts("send-message:1") == 1

        # Explicit store switching via RateLimiter.store() and rate_limiter() helper
        assert await RateLimiter.store("alt").attempts("send-message:1") == 0
        assert await rate_limiter("alt").increment("send-message:1", amount=2) == 2
        assert await RateLimiter.attempts("send-message:1") == 1

        # Blank cache.limiter falls back to cache.default
        app.config.set("cache.limiter", "   ")
        app.config.set("cache.default", "alt")
        assert await RateLimiter.attempts("send-message:1") == 2

        # AboutCommand reports Rate Limiter driver cleanly
        sections = AboutCommand.collect_sections(app)
        assert sections["Drivers"]["Rate Limiter"] == "alt"

        app.config.set("cache.limiter", "redis")
        sections_with_limiter = AboutCommand.collect_sections(app)
        assert sections_with_limiter["Drivers"]["Rate Limiter"] == "redis"

        # Invalid cache.limiter raises ConfigurationError; AboutCommand flags it explicitly
        app.config.set("cache.limiter", 123)
        sections_invalid_limiter = AboutCommand.collect_sections(app)
        assert sections_invalid_limiter["Drivers"]["Rate Limiter"] == "INVALID (int)"
        with pytest.raises(ConfigurationError, match="cache.limiter"):
            await RateLimiter.attempts("send-message:1")

        app.config.set("cache.limiter", "missing_store")
        with pytest.raises(ValueError, match="Unsupported cache driver"):
            await RateLimiter.attempts("send-message:1")


async def test_rate_limiter_custom_driver_without_native_ttl_fallback() -> None:
    class _BareDictDriver(CacheDriver):
        def __init__(self) -> None:
            super().__init__()
            self.items: dict[str, Any] = {}

        async def get(self, key: str, default: Any = None) -> Any:
            return self.items.get(key, default)

        async def set(self, key: str, value: Any, ttl: float | None = None) -> bool:
            self.items[key] = value
            return True

        async def forget(self, key: str) -> bool:
            return self.items.pop(key, None) is not None

        async def has(self, key: str) -> bool:
            return key in self.items

        async def flush(self) -> bool:
            self.items.clear()
            return True

    clock_state = {"now": 500.0}
    bare = _BareDictDriver()
    limiter = RateLimiterManager(driver=bare, clock=lambda: clock_state["now"])

    assert await limiter.attempt("custom:1", 2, lambda: "first", decay_seconds=30) == "first"
    assert await limiter.attempt("custom:1", 2, lambda: "second", decay_seconds=30) == "second"
    assert await limiter.attempt("custom:1", 2, lambda: "third", decay_seconds=30) is False
    assert await limiter.available_in("custom:1") == 30

    # Decrement preserves timer and clears when reaching zero
    assert await limiter.decrement("custom:1", amount=1) == 1
    assert await limiter.available_in("custom:1") == 30
    assert await limiter.increment("custom:1", amount=2) == 3

    # Advance past expiry: self-heals on read/attempt
    clock_state["now"] += 30.1
    assert await limiter.available_in("custom:1") == 0
    assert await limiter.attempts("custom:1") == 0
    assert await limiter.attempt("custom:1", 2, lambda: "reset", decay_seconds=30) == "reset"

    await limiter.clear("custom:1")
    assert await limiter.attempts("custom:1") == 0
    assert await limiter.available_in("custom:1") == 0


async def test_rate_limiter_fake_clock_advance_and_nested_context() -> None:
    app, _ = _make_memory_app()

    with bind_container(app.container):
        with RateLimiter.fake() as fake:
            assert isinstance(fake, RateLimiterFake)
            assert RateLimiter.is_faked() is True
            assert await RateLimiter.attempt("send:1", 2, lambda: True, decay_seconds=60) is True
            assert await rate_limiter().attempt("send:1", 2, lambda: True, decay_seconds=60) is True
            assert await RateLimiter.attempt("send:1", 2, lambda: True, decay_seconds=60) is False
            assert await RateLimiter.available_in("send:1") == 60

            # Separate store stays isolated inside fake
            assert await RateLimiter.store("other").attempts("send:1") == 0

            # Nested fake restores outer fake cleanly
            async with RateLimiter.fake() as inner_fake:
                assert await RateLimiter.attempts("send:1") == 0
                await inner_fake.increment("inner:1", decay_seconds=10)
                assert await RateLimiter.available_in("inner:1") == 10

            # Outer fake state is intact
            assert await RateLimiter.too_many_attempts("send:1", 2) is True
            fake.advance(59.5)
            assert await RateLimiter.available_in("send:1") == 1
            fake.travel(0.5)
            assert await RateLimiter.available_in("send:1") == 0
            assert await RateLimiter.attempt("send:1", 2, lambda: "after-reset") == "after-reset"

            fake.reset()
            assert await RateLimiter.attempts("send:1") == 0

        assert RateLimiter.is_faked() is False
        assert await RateLimiter.attempts("send:1") == 0


async def test_rate_limiter_input_validation_and_isolation() -> None:
    app_a, _ = _make_memory_app()
    app_b, _ = _make_memory_app()

    with bind_container(app_a.container):
        await RateLimiter.increment("shared-key", amount=2)
        assert await RateLimiter.attempts("shared-key") == 2

    with bind_container(app_b.container):
        assert await RateLimiter.attempts("shared-key") == 0

        bad_key: Any = 123
        with pytest.raises(TypeError, match="key must be a str"):
            await RateLimiter.attempts(bad_key)
        with pytest.raises(ValueError, match="empty"):
            await RateLimiter.attempts("   ")
        with pytest.raises(ValueError, match="NUL, CR, or LF"):
            await RateLimiter.increment("bad\nkey")

        with pytest.raises(TypeError, match="max_attempts"):
            await RateLimiter.too_many_attempts("k", True)
        with pytest.raises(ValueError, match="max_attempts"):
            await RateLimiter.remaining("k", -1)

        with pytest.raises(TypeError, match="decay_seconds"):
            await RateLimiter.increment("k", decay_seconds=True)
        for bad_decay in (0, -5, math.nan, math.inf):
            with pytest.raises(ValueError, match="decay_seconds"):
                await RateLimiter.increment("k", decay_seconds=bad_decay)

        with pytest.raises(TypeError, match="amount"):
            await RateLimiter.increment("k", amount=True)
        with pytest.raises(ValueError, match="amount"):
            await RateLimiter.increment("k", amount=0)

        # Non-callable callback fails validation without consuming quota
        bad_cb: Any = "not-callable"
        with pytest.raises(TypeError, match="callable"):
            await RateLimiter.attempt("k", 1, bad_cb)
        assert await RateLimiter.attempts("k") == 0

        # Bare Container isolation via WeakKeyDictionary
        bare_container = Container()
        bare_container.instance(
            Cache, Cache(config=Config({"cache": {"default": "memory"}}), default_driver="memory")
        )
        with bind_container(bare_container):
            mgr1 = RateLimiterManager.get_instance()
            mgr2 = RateLimiterManager.get_instance()
            assert mgr1 is mgr2
            assert mgr1 is not app_b.container.resolve(RateLimiterManager)
            await mgr1.increment("bare:1")
            assert await mgr1.attempts("bare:1") == 1


async def test_rate_limiter_attempt_cancellation_consumes_attempt_and_propagates() -> None:
    app, clock = _make_memory_app()
    entered = asyncio.Event()

    with bind_container(app.container):
        async def slow_cb() -> str:
            entered.set()
            await asyncio.sleep(10)
            return "done"

        task = asyncio.create_task(
            RateLimiter.attempt("cancel:1", 2, slow_cb, decay_seconds=45)
        )
        await entered.wait()
        task.cancel()

        with pytest.raises(asyncio.CancelledError):
            await task

        # Cancellation consumes the attempt and keeps the window consistent
        assert await RateLimiter.attempts("cancel:1") == 1
        assert await RateLimiter.remaining("cancel:1", 2) == 1
        assert await RateLimiter.available_in("cancel:1") == 45

        assert await RateLimiter.attempt("cancel:1", 2, lambda: "second", decay_seconds=45) == "second"
        assert await RateLimiter.attempt("cancel:1", 2, lambda: "third", decay_seconds=45) is False

        clock["now"] += 45.0
        assert await RateLimiter.attempts("cancel:1") == 0


async def test_rate_limiter_exact_expiration_boundaries_and_backwards_clock() -> None:
    # 1. Native TTL MemoryDriver boundaries & backwards clock shift
    clock = {"now": 1000.0}
    mem_driver = MemoryDriver(prefix="boundary:", clock=lambda: clock["now"])
    mem_limiter = RateLimiterManager(driver=mem_driver, clock=lambda: clock["now"])

    assert await mem_limiter.attempt("win:1", 2, lambda: "a", decay_seconds=60) == "a"
    assert await mem_limiter.attempt("win:1", 2, lambda: "b", decay_seconds=60) == "b"

    # Immediately before expiration (1ms remaining)
    clock["now"] = 1059.999
    assert await mem_limiter.available_in("win:1") == 1
    assert await mem_limiter.attempts("win:1") == 2
    assert await mem_limiter.too_many_attempts("win:1", 2) is True
    assert await mem_limiter.attempt("win:1", 2, lambda: "c", decay_seconds=60) is False

    # Clock moving slightly backwards while active stays safe and active
    clock["now"] = 1050.0
    assert await mem_limiter.available_in("win:1") == 10
    assert await mem_limiter.attempts("win:1") == 2

    # Exactly at expiration timestamp
    clock["now"] = 1060.0
    assert await mem_limiter.available_in("win:1") == 0
    assert await mem_limiter.attempts("win:1") == 0
    assert await mem_limiter.too_many_attempts("win:1", 2) is False
    assert await mem_limiter.attempt("win:1", 2, lambda: "fresh", decay_seconds=60) == "fresh"
    assert await mem_limiter.available_in("win:1") == 60

    # Immediately after expiration
    clock["now"] = 1120.001
    assert await mem_limiter.available_in("win:1") == 0
    assert await mem_limiter.attempts("win:1") == 0

    # 2. Custom non-native TTL driver exact boundary check
    class _ClockDictDriver(CacheDriver):
        def __init__(self) -> None:
            super().__init__()
            self.items: dict[str, Any] = {}

        async def get(self, key: str, default: Any = None) -> Any:
            return self.items.get(key, default)

        async def set(self, key: str, value: Any, ttl: float | None = None) -> bool:
            self.items[key] = value
            return True

        async def forget(self, key: str) -> bool:
            return self.items.pop(key, None) is not None

        async def has(self, key: str) -> bool:
            return key in self.items

        async def flush(self) -> bool:
            self.items.clear()
            return True

    timer_clock = {"now": 2000.0}
    timer_limiter = RateLimiterManager(driver=_ClockDictDriver(), clock=lambda: timer_clock["now"])
    assert await timer_limiter.attempt("t:1", 1, lambda: True, decay_seconds=30) is True
    timer_clock["now"] = 2029.999
    assert await timer_limiter.available_in("t:1") == 1
    assert await timer_limiter.too_many_attempts("t:1", 1) is True
    timer_clock["now"] = 2030.0
    assert await timer_limiter.available_in("t:1") == 0
    assert await timer_limiter.attempts("t:1") == 0
    assert await timer_limiter.attempt("t:1", 1, lambda: True, decay_seconds=30) is True


async def test_rate_limiter_propagates_cache_driver_failures() -> None:
    class _FailingNativeDriver(CacheDriver):
        def __init__(self, fail_op: str) -> None:
            super().__init__()
            self.fail_op = fail_op

        async def get(self, key: str, default: Any = None) -> Any:
            if self.fail_op == "get":
                raise ConnectionError("cache get failed")
            return default

        async def set(self, key: str, value: Any, ttl: float | None = None) -> bool:
            if self.fail_op == "set":
                raise ConnectionError("cache set failed")
            return True

        async def forget(self, key: str) -> bool:
            if self.fail_op == "forget":
                raise ConnectionError("cache forget failed")
            return True

        async def has(self, key: str) -> bool:
            return False

        async def flush(self) -> bool:
            return True

        async def ttl(self, key: str) -> float | None:
            if self.fail_op == "ttl":
                raise ConnectionError("cache ttl failed")
            return None

        async def increment(self, key: str, value: int = 1, ttl: float | None = None) -> int:
            if self.fail_op == "increment":
                raise ConnectionError("cache increment failed")
            return value

        async def _atomic_increment_if_below(
            self,
            key: str,
            max_value: int,
            amount: int = 1,
            ttl: float | None = None,
        ) -> tuple[bool, int]:
            if self.fail_op == "atomic_inc":
                raise ConnectionError("cache atomic increment failed")
            return True, 1

    callback_calls: list[str] = []

    def guarded_cb() -> str:
        callback_calls.append("called")
        return "should-not-run"

    with pytest.raises(ConnectionError, match="cache get failed"):
        await RateLimiterManager(driver=_FailingNativeDriver("get")).attempts("k")
    with pytest.raises(ConnectionError, match="cache get failed"):
        await RateLimiterManager(driver=_FailingNativeDriver("get")).too_many_attempts("k", 5)
    with pytest.raises(ConnectionError, match="cache get failed"):
        await RateLimiterManager(driver=_FailingNativeDriver("get")).remaining("k", 5)

    with pytest.raises(ConnectionError, match="cache atomic increment failed"):
        await RateLimiterManager(driver=_FailingNativeDriver("atomic_inc")).attempt("k", 5, guarded_cb)
    assert callback_calls == []

    with pytest.raises(ConnectionError, match="cache increment failed"):
        await RateLimiterManager(driver=_FailingNativeDriver("increment")).increment("k")

    with pytest.raises(ConnectionError, match="cache ttl failed"):
        await RateLimiterManager(driver=_FailingNativeDriver("ttl")).available_in("k")

    with pytest.raises(ConnectionError, match="cache forget failed"):
        await RateLimiterManager(driver=_FailingNativeDriver("forget")).clear("k")

    # Custom non-native driver set() failure must also fail loud and skip callback
    class _FailingSetDriver(CacheDriver):
        async def get(self, key: str, default: Any = None) -> Any:
            return default

        async def set(self, key: str, value: Any, ttl: float | None = None) -> bool:
            raise OSError("disk full")

        async def forget(self, key: str) -> bool:
            return True

        async def has(self, key: str) -> bool:
            return False

        async def flush(self) -> bool:
            return True

    with pytest.raises(OSError, match="disk full"):
        await RateLimiterManager(driver=_FailingSetDriver()).attempt("k", 5, guarded_cb)
    assert callback_calls == []


async def test_rate_limiter_long_unicode_case_sensitive_and_prefix_collision_keys() -> None:
    app_a, _ = _make_memory_app()
    app_b, _ = _make_memory_app()

    long_key = "k:" + ("x" * 2048)
    unicode_key = "send-message:utilisateur-élodie-🚀-東京"

    with bind_container(app_a.container):
        cache_mgr = app_a.container.resolve(Cache)
        # Pre-seed regular cache keys mimicking internal timer/key shapes
        await cache_mgr.set("shared", {"raw": "value"}, ttl=60)
        await cache_mgr.set("shared:timer", 999999.0, ttl=60)

        assert await RateLimiter.attempt(long_key, 2, lambda: "long-ok") == "long-ok"
        assert await RateLimiter.attempts(long_key) == 1

        assert await RateLimiter.attempt(unicode_key, 2, lambda: "uni-ok") == "uni-ok"
        assert await RateLimiter.attempts(unicode_key) == 1

        # Keys are case-sensitive
        assert await RateLimiter.increment("Action:User", amount=2) == 2
        assert await RateLimiter.attempts("action:user") == 0
        assert await RateLimiter.increment("action:user", amount=1) == 1
        assert await RateLimiter.attempts("Action:User") == 2

        # Same logical key across different stores on same app remains isolated
        assert await RateLimiter.attempt("shared", 2, lambda: "mem-ok") == "mem-ok"
        assert await RateLimiter.store("secondary").attempts("shared") == 0
        assert await RateLimiter.store("secondary").increment("shared", amount=3) == 3
        assert await RateLimiter.attempts("shared") == 1

        # Regular cache payloads remain untouched
        assert await cache_mgr.get("shared") == {"raw": "value"}
        assert await cache_mgr.get("shared:timer") == 999999.0

    # Same logical key across separate applications remains isolated
    with bind_container(app_b.container):
        assert await RateLimiter.attempts("shared") == 0
        assert await RateLimiter.attempts(unicode_key) == 0
        assert await RateLimiter.attempts("Action:User") == 0


async def test_rate_limiter_fake_default_store_chaining_prefix_and_caching() -> None:
    cfg = Config(
        {
            "cache": {
                "default": "redis",
                "limiter": None,
                "limiter_prefix": "custom_rl:",
                "stores": {
                    "redis": {"driver": "redis", "host": "127.0.0.1", "port": 1},
                    "secondary": {"driver": "memory"},
                },
            }
        }
    )
    app = Application(config=cfg, auto_discover_providers=False, auto_discover_packages=False)

    with bind_container(app.container), RateLimiter.fake():
        # Default bucket aligns with cache.default="redis" when cache.limiter is None
        assert await RateLimiter.increment("k") == 1
        assert await RateLimiter.store("redis").attempts("k") == 1
        assert await RateLimiter.store("secondary").attempts("k") == 0

        # Inherits configured cache.limiter_prefix
        assert RateLimiter.store("redis").prefix == "custom_rl:"

        # Manager instances are cached per store and chained .store().store() stays faked
        mgr_a = RateLimiter.store("alpha")
        assert RateLimiter.store("alpha") is mgr_a
        chained = mgr_a.store("beta")
        assert isinstance(chained.resolve_driver(), MemoryDriver)
        assert await chained.increment("chain:1") == 1
        assert await RateLimiter.store("beta").attempts("chain:1") == 1

        # Literal store name "__default__" stays isolated from explicit default store
        assert await RateLimiter.store("__default__").attempts("k") == 0


async def test_rate_limiter_custom_driver_collision_nan_orphan_and_no_super_init() -> None:
    class _NoSuperBareDriver(CacheDriver):
        def __init__(self) -> None:
            # Deliberately omit super().__init__() to verify lazy lock-state init
            self.items: dict[str, Any] = {}

        async def get(self, key: str, default: Any = None) -> Any:
            return self.items.get(key, default)

        async def set(self, key: str, value: Any, ttl: float | None = None) -> bool:
            self.items[key] = value
            return True

        async def forget(self, key: str) -> bool:
            return self.items.pop(key, None) is not None

        async def has(self, key: str) -> bool:
            return key in self.items

        async def flush(self) -> bool:
            self.items.clear()
            return True

    clock_state = {"now": 1000.0}
    bare = _NoSuperBareDriver()
    mgr = RateLimiterManager(driver=bare, clock=lambda: clock_state["now"])

    # Disjoint counter/timer namespaces prevent "foo:timer", "c:foo", and "t:foo" collisions
    assert await mgr.attempt("foo", 1, lambda: "first", decay_seconds=60) == "first"
    assert await mgr.too_many_attempts("foo", 1) is True

    assert await mgr.attempt("foo:timer", 2, lambda: "ok-timer", decay_seconds=60) == "ok-timer"
    await mgr.clear("foo:timer")
    assert await mgr.too_many_attempts("foo", 1) is True
    assert await mgr.available_in("foo") == 60

    assert await mgr.attempt("t:foo", 1, lambda: "ok-t", decay_seconds=60) == "ok-t"
    assert await mgr.attempt("c:foo", 1, lambda: "ok-c", decay_seconds=60) == "ok-c"
    assert await mgr.too_many_attempts("foo", 1) is True

    # Non-finite (NaN / inf) and bool timers self-heal without crashing
    for bad_timer in ("nan", float("inf"), True):
        await bare.set(f"{mgr.prefix}c:badt", 5)
        await bare.set(f"{mgr.prefix}t:badt", bad_timer)
        assert await mgr.available_in("badt") == 0
        assert await mgr.attempts("badt") == 0

    # Orphaned counter (missing timer key) is purged rather than locked out forever
    await bare.set(f"{mgr.prefix}c:orphan", 5)
    assert await mgr.available_in("orphan") == 0
    assert await mgr.attempts("orphan") == 0
    assert await mgr.attempt("orphan", 1, lambda: "recovered", decay_seconds=30) == "recovered"


async def test_rate_limiter_lock_timeout_fails_closed_and_native_ttl_expiry_race() -> None:
    class _SlowSetDriver(CacheDriver):
        def __init__(self) -> None:
            super().__init__()
            self.items: dict[str, Any] = {}

        async def get(self, key: str, default: Any = None) -> Any:
            return self.items.get(key, default)

        async def set(self, key: str, value: Any, ttl: float | None = None) -> bool:
            await asyncio.sleep(0.05)
            self.items[key] = value
            return True

        async def forget(self, key: str) -> bool:
            return self.items.pop(key, None) is not None

        async def has(self, key: str) -> bool:
            return key in self.items

        async def flush(self) -> bool:
            self.items.clear()
            return True

        @asynccontextmanager
        async def _acquire_key_lock(
            self,
            key: str,
            lock_timeout: float = 10.0,
            *,
            raise_on_timeout: bool = False,
        ) -> AsyncGenerator[bool, None]:
            async with super()._acquire_key_lock(
                key, lock_timeout=0.01, raise_on_timeout=raise_on_timeout
            ) as acquired:
                yield acquired

    slow = _SlowSetDriver()
    mgr = RateLimiterManager(driver=slow)

    outcomes = await asyncio.gather(
        *(mgr.attempt("race-lock", 1, lambda: "ok", decay_seconds=60) for _ in range(4)),
        return_exceptions=True,
    )
    assert outcomes.count("ok") == 1
    assert any(isinstance(item, TimeoutError) for item in outcomes)

    # Custom native-TTL driver expiring between get() and ttl() resets cleanly with fresh TTL
    class _ExpiringRaceDriver(CacheDriver):
        def __init__(self) -> None:
            super().__init__()
            self.items: dict[str, Any] = {}
            self.set_ttls: list[float | None] = []
            self.expired_mid_read = False

        async def get(self, key: str, default: Any = None) -> Any:
            return self.items.get(key, default)

        async def set(self, key: str, value: Any, ttl: float | None = None) -> bool:
            self.set_ttls.append(ttl)
            self.items[key] = value
            return True

        async def forget(self, key: str) -> bool:
            return self.items.pop(key, None) is not None

        async def has(self, key: str) -> bool:
            return False if self.expired_mid_read else (key in self.items)

        async def flush(self) -> bool:
            self.items.clear()
            return True

        async def ttl(self, key: str) -> float | None:
            if self.expired_mid_read:
                return None
            return 30.0

    race_drv = _ExpiringRaceDriver()
    await race_drv.set("rate_limiter:race", 4, ttl=60.0)
    race_drv.set_ttls.clear()
    race_drv.expired_mid_read = True
    race_mgr = RateLimiterManager(driver=race_drv)
    assert await race_mgr.attempt("race", 5, lambda: "fresh", decay_seconds=45) == "fresh"
    assert race_drv.set_ttls == [45.0]
    assert race_drv.items["rate_limiter:race"] == 1


async def test_rate_limiter_negative_counter_eternal_healing_bounds_and_lifecycle(
    caplog: pytest.LogCaptureFixture,
) -> None:
    clock = {"now": 1000.0}
    mem = MemoryDriver(prefix="edge:", default_ttl=None, clock=lambda: clock["now"])
    mgr = RateLimiterManager(driver=mem, clock=lambda: clock["now"])

    # Negative counter cannot bypass max_attempts=0 and resets cleanly on positive limit
    await mem.set("rate_limiter:neg", -2, ttl=60)
    assert await mgr.too_many_attempts("neg", 0) is True
    assert await mgr.attempt("neg", 0, lambda: "bypassed", decay_seconds=60) is False
    assert await mgr.attempt("neg", 2, lambda: "ok", decay_seconds=60) == "ok"
    assert await mgr.attempts("neg") == 1

    # Eternal TTL-less key in MemoryDriver is healed on attempt() / increment()
    await mem.set("rate_limiter:eternal", 1, ttl=None)
    assert await mgr.available_in("eternal") == 0
    assert await mgr.attempt("eternal", 5, lambda: "ok", decay_seconds=30) == "ok"
    assert await mgr.available_in("eternal") == 30

    # MemoryDriver.increment rejects bool and float consistently
    await mem.set("rate_limiter:badbool", True, ttl=30)
    with pytest.raises(TypeError, match="bool"):
        await mgr.increment("badbool")
    await mem.set("rate_limiter:badfloat", 1.5, ttl=30)
    with pytest.raises(TypeError, match="float"):
        await mgr.increment("badfloat")

    # Numeric upper bounds reject precision-losing / overflowing Lua values cleanly
    with pytest.raises(ValueError, match="max_attempts"):
        await mgr.attempt("k", 10**20, lambda: "ok")
    with pytest.raises(ValueError, match="amount"):
        await mgr.increment("k", amount=10**20)
    with pytest.raises(ValueError, match="decay_seconds"):
        await mgr.increment("k", decay_seconds=1e300)

    # Production memory-driver warning on startup + standalone RateLimiterManager closed on shutdown
    prod_app = Application(
        config={
            "app": {"env": "production", "key": "a" * 64},
            "cache": {"default": "memory", "stores": {"memory": {"driver": "memory"}}},
        },
        auto_discover_providers=False,
        auto_discover_packages=False,
    )
    standalone_mgr = RateLimiterManager(
        config=Config({"cache": {"default": "memory"}}),
    )
    assert standalone_mgr._owns_cache
    prod_app.container.instance(RateLimiterManager, standalone_mgr)

    with caplog.at_level(logging.WARNING, logger="swiftpy.core.application"):
        await prod_app.startup()
    assert any("process-local 'memory' cache driver in production" in rec.message for rec in caplog.records)

    await prod_app.shutdown()
    assert not standalone_mgr._owns_cache
    assert standalone_mgr._cache is None
