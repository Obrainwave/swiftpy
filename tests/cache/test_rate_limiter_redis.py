from __future__ import annotations

import asyncio
import os
import uuid
from collections.abc import AsyncGenerator
from typing import Any

import pytest
import redis.asyncio as aioredis
from redis.exceptions import (
    NoPermissionError,
    OutOfMemoryError,
    ReadOnlyError,
    RedisError,
    ResponseError,
)

from swiftpy import Application, Cache, Config, RateLimiter, RateLimiterManager
from swiftpy.cache.drivers.redis import RedisDriver
from swiftpy.core.container import bind_container


async def _delete_prefix_keys(driver: RedisDriver, prefix: str) -> None:
    assert prefix, "Refusing prefix cleanup with an empty prefix"
    client = await driver.get_client()
    batch: list[str] = []
    async for raw_key in client.scan_iter(match=f"{prefix}*", count=200):
        batch.append(raw_key.decode("utf-8") if isinstance(raw_key, bytes) else str(raw_key))
        if len(batch) >= 200:
            await client.unlink(*batch)
            batch.clear()
    if batch:
        await client.unlink(*batch)


@pytest.fixture
async def redis_limiter_app() -> AsyncGenerator[tuple[Application, str, RedisDriver], None]:
    prefix = f"rl_redis_test:{uuid.uuid4().hex[:8]}:"
    host = os.getenv("REDIS_HOST", "127.0.0.1")
    port = int(os.getenv("REDIS_PORT", "6379"))
    password = os.getenv("REDIS_PASSWORD") or None
    test_db = int(os.getenv("REDIS_TEST_DB", "15"))

    cfg = Config(
        {
            "cache": {
                "default": "memory",
                "limiter": "redis",
                "prefix": prefix,
                "stores": {
                    "memory": {"driver": "memory", "prefix": prefix},
                    "redis": {
                        "driver": "redis",
                        "host": host,
                        "port": port,
                        "password": password,
                        "database": test_db,
                        "prefix": prefix,
                        "ttl": 3600,
                    },
                },
            }
        }
    )
    app = Application(config=cfg, auto_discover_providers=False, auto_discover_packages=False)
    driver = app.container.resolve(Cache).driver("redis")
    assert isinstance(driver, RedisDriver)
    try:
        client = await driver.get_client()
        await client.ping()
    except (ConnectionError, TimeoutError, OSError, RedisError) as exc:
        await app.shutdown()
        pytest.skip(f"Redis integration server unavailable: {exc}")

    try:
        yield app, prefix, driver
    finally:
        try:
            await _delete_prefix_keys(driver, prefix)
        except (ConnectionError, TimeoutError, OSError, RedisError):
            pass
        finally:
            await app.shutdown()


@pytest.mark.redis
@pytest.mark.asyncio
async def test_rate_limiter_redis_store_attempt_decay_clear_and_prefix_cleanup(
    redis_limiter_app: tuple[Application, str, RedisDriver],
) -> None:
    app, prefix, driver = redis_limiter_app
    client = await driver.get_client()
    canary_key = f"rl_unrelated_canary:{uuid.uuid4().hex[:8]}"
    await client.set(canary_key, "keep-me", ex=60)

    try:
        with bind_container(app.container):
            # cache.limiter = "redis" resolves RedisDriver even though cache.default = "memory"
            cache_mgr = app.container.resolve(Cache)
            await cache_mgr.driver("redis").set("send-message:1", {"payload": "safe"}, ttl=60)

            assert await RateLimiter.attempt("send-message:1", 2, lambda: "one", decay_seconds=10) == "one"
            assert await RateLimiter.attempt("send-message:1", 2, lambda: "two", decay_seconds=10) == "two"
            assert await RateLimiter.attempt("send-message:1", 2, lambda: "three", decay_seconds=10) is False
            assert await RateLimiter.attempts("send-message:1") == 2
            assert await RateLimiter.too_many_attempts("send-message:1", 2) is True
            assert await RateLimiter.remaining("send-message:1", 2) == 0

            avail = await RateLimiter.available_in("send-message:1")
            assert 1 <= avail <= 10

            # Regular cache value on the exact same logical key was not overwritten
            assert await cache_mgr.driver("redis").get("send-message:1") == {"payload": "safe"}

            # Decrement preserves TTL and deletes key on 0
            assert await RateLimiter.decrement("send-message:1") == 1
            assert 1 <= await RateLimiter.available_in("send-message:1") <= 10
            assert await RateLimiter.decrement("send-message:1", amount=5) == 0
            assert await RateLimiter.available_in("send-message:1") == 0

            # increment(amount=5) + short window expiry + clear()
            assert await RateLimiter.increment("burst:1", decay_seconds=0.15, amount=5) == 5
            assert await RateLimiter.too_many_attempts("burst:1", 5) is True
            await asyncio.sleep(0.2)
            assert await RateLimiter.attempts("burst:1") == 0
            assert await RateLimiter.available_in("burst:1") == 0

            assert await RateLimiter.increment("clearme:1", decay_seconds=30, amount=2) == 2
            await RateLimiter.clear("clearme:1")
            assert await RateLimiter.attempts("clearme:1") == 0
            assert await RateLimiter.available_in("clearme:1") == 0

            # Prefix-scoped cleanup removes only this test's keys and leaves unrelated keys intact
            await _delete_prefix_keys(driver, prefix)
            assert await client.get(canary_key) == "keep-me"
    finally:
        await client.unlink(canary_key)


@pytest.mark.redis
@pytest.mark.asyncio
async def test_rate_limiter_redis_rejects_non_integer_corruption(
    redis_limiter_app: tuple[Application, str, RedisDriver],
) -> None:
    app, _, _ = redis_limiter_app
    with bind_container(app.container):
        cache_mgr = app.container.resolve(Cache)
        driver = cache_mgr.driver("redis")
        manager = app.container.resolve(RateLimiterManager)
        await driver.set(f"{manager.prefix}corrupt:1", "not-an-int", ttl=30)

        with pytest.raises(TypeError, match="Cannot increment non-numeric"):
            await RateLimiter.attempt("corrupt:1", 5, lambda: "nope")
        with pytest.raises(TypeError, match="not an integer"):
            await RateLimiter.attempts("corrupt:1")


@pytest.mark.redis
@pytest.mark.asyncio
async def test_rate_limiter_redis_eternal_healing_negative_clamp_evalsha_and_response_errors(
    redis_limiter_app: tuple[Application, str, RedisDriver],
) -> None:
    app, prefix, driver = redis_limiter_app
    client = await driver.get_client()

    with bind_container(app.container):
        # 1. Eternal key (PTTL == -1) is healed with decay_seconds on attempt() and increment()
        eternal_key = f"{prefix}rate_limiter:eternal"
        await client.set(eternal_key, "1")
        assert await client.pttl(eternal_key) == -1
        assert await RateLimiter.attempt("eternal", 5, lambda: "ok", decay_seconds=25) == "ok"
        assert 1 <= await RateLimiter.available_in("eternal") <= 25

        eternal_inc_key = f"{prefix}rate_limiter:eternal_inc"
        await client.set(eternal_inc_key, "2")
        assert await client.pttl(eternal_inc_key) == -1
        assert await RateLimiter.increment("eternal_inc", decay_seconds=20, amount=1) == 3
        assert 1 <= await RateLimiter.available_in("eternal_inc") <= 20

        # 2. Negative counter in Redis cannot bypass max_attempts=0 and resets cleanly on positive cap
        neg_key = f"{prefix}rate_limiter:neg0"
        await client.set(neg_key, "-2", ex=60)
        assert await RateLimiter.attempt("neg0", 0, lambda: "bypass", decay_seconds=60) is False
        assert await RateLimiter.attempt("neg0", 3, lambda: "ok", decay_seconds=60) == "ok"
        assert await RateLimiter.attempts("neg0") == 1

        # 3. Cached EVALSHA scripts are registered on RedisDriver
        assert "incr_if_below" in driver._scripts
        assert "incr_with_ttl" in driver._scripts
        assert await RateLimiter.decrement("neg0") == 0
        assert "clamped_decr" in driver._scripts

        # 4. Sub-millisecond float TTL in set()/add() clamps to >= 1ms instead of invalid PX 0
        assert await driver.set("subms:set", "v", ttl=0.0005) is True
        assert await driver.add("subms:add", "v", ttl=0.0005) is True

    # 5. Operational Redis ResponseErrors propagate intact (never masked as TypeError)
    class _FailingEvalRedis(aioredis.Redis):
        def __init__(self, exc: ResponseError) -> None:
            self._exc = exc

        def register_script(self, script: bytes | str | memoryview) -> Any:
            async def _run(*_args: Any, **_kwargs: Any) -> Any:
                raise self._exc

            return _run

    for err_cls, err_msg in (
        (ReadOnlyError, "READONLY You can't write against a read only replica."),
        (OutOfMemoryError, "OOM command not allowed when used memory > 'maxmemory'."),
        (NoPermissionError, "NOPERM user has no permissions to run 'evalsha'"),
    ):
        failing_drv = RedisDriver(
            redis_client=_FailingEvalRedis(err_cls(err_msg)),
            prefix="err_test:",
        )
        failing_mgr = RateLimiterManager(driver=failing_drv)
        with pytest.raises(err_cls):
            await failing_mgr.attempt("k", 5, lambda: "nope")
        with pytest.raises(err_cls):
            await failing_mgr.increment("k")
        with pytest.raises(err_cls):
            await failing_mgr.decrement("k")
