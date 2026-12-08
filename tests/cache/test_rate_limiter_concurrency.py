from __future__ import annotations

import asyncio
import os
import uuid

import pytest
from redis.exceptions import RedisError

from swiftpy import Application, Cache, Config, RateLimiter, RateLimiterManager
from swiftpy.cache.drivers.redis import RedisDriver
from swiftpy.core.container import bind_container


async def _cleanup_redis_prefix(driver: RedisDriver, prefix: str) -> None:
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


async def test_rate_limiter_memory_concurrent_attempt_and_increment() -> None:
    app = Application(
        config={"cache": {"default": "memory", "stores": {"memory": {"driver": "memory"}}}},
        auto_discover_providers=False,
        auto_discover_packages=False,
    )
    executed = 0

    async def work() -> str:
        nonlocal executed
        executed += 1
        await asyncio.sleep(0)
        return "ok"

    try:
        with bind_container(app.container):
            results = await asyncio.gather(
                *(RateLimiter.attempt("conc-mem:1", 5, work, decay_seconds=60) for _ in range(50))
            )
            assert executed == 5
            assert results.count("ok") == 5
            assert results.count(False) == 45
            assert await RateLimiter.attempts("conc-mem:1") == 5

            counts = await asyncio.gather(
                *(RateLimiter.increment("conc-mem:2", decay_seconds=60) for _ in range(50))
            )
            assert sorted(counts) == list(range(1, 51))
    finally:
        await app.shutdown()


async def test_rate_limiter_memory_concurrent_mixed_limits_and_decays() -> None:
    app = Application(
        config={"cache": {"default": "memory", "stores": {"memory": {"driver": "memory"}}}},
        auto_discover_providers=False,
        auto_discover_packages=False,
    )

    async def ok_cb() -> str:
        await asyncio.sleep(0)
        return "ok"

    try:
        with bind_container(app.container):
            # First caller opens the 60s window; subsequent callers with 120s must not extend it
            first = await RateLimiter.attempt("shared-mem", 5, ok_cb, decay_seconds=60)
            assert first == "ok"

            mixed_tasks = [
                RateLimiter.attempt("shared-mem", 5, ok_cb, decay_seconds=60)
                for _ in range(8)
            ] + [
                RateLimiter.attempt("shared-mem", 10, ok_cb, decay_seconds=120)
                for _ in range(8)
            ]
            mixed_results = await asyncio.gather(*mixed_tasks)
            # At most 9 more executions fit before hitting cap=10 (plus the initial 1 = 10 total)
            assert mixed_results.count("ok") == 9
            assert mixed_results.count(False) == 7
            assert await RateLimiter.attempts("shared-mem") == 10
            assert 1 <= await RateLimiter.available_in("shared-mem") <= 60
    finally:
        await app.shutdown()


@pytest.mark.redis
@pytest.mark.asyncio
async def test_rate_limiter_redis_concurrent_attempt_increment_and_mixed_limits() -> None:
    prefix = f"rl_conc_{uuid.uuid4().hex[:8]}:"
    test_db = int(os.getenv("REDIS_TEST_DB", "15"))
    cfg = Config(
        {
            "cache": {
                "default": "redis",
                "limiter": "redis",
                "prefix": prefix,
                "stores": {
                    "redis": {
                        "driver": "redis",
                        "host": os.getenv("REDIS_HOST", "127.0.0.1"),
                        "port": int(os.getenv("REDIS_PORT", "6379")),
                        "password": os.getenv("REDIS_PASSWORD") or None,
                        "database": test_db,
                        "prefix": prefix,
                        "max_connections": 50,
                    }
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

    executed = 0

    def sync_work() -> str:
        nonlocal executed
        executed += 1
        return "ok"

    try:
        with bind_container(app.container):
            results = await asyncio.gather(
                *(RateLimiter.attempt("conc-red:1", 5, sync_work, decay_seconds=60) for _ in range(50))
            )
            assert executed == 5
            assert results.count("ok") == 5
            assert results.count(False) == 45
            assert await RateLimiter.attempts("conc-red:1") == 5

            counts = await asyncio.gather(
                *(RateLimiter.increment("conc-red:2", decay_seconds=60) for _ in range(50))
            )
            assert sorted(counts) == list(range(1, 51))

            # Concurrent mixed limits/decays preserve the creator's window expiration
            assert await RateLimiter.attempt("conc-red:mixed", 5, lambda: "init", decay_seconds=30) == "init"
            mixed_out = await asyncio.gather(
                *(
                    RateLimiter.attempt("conc-red:mixed", 5, lambda: "ok", decay_seconds=30)
                    for _ in range(8)
                ),
                *(
                    RateLimiter.attempt("conc-red:mixed", 10, lambda: "ok", decay_seconds=120)
                    for _ in range(8)
                ),
            )
            assert mixed_out.count("ok") == 9
            assert mixed_out.count(False) == 7
            assert await RateLimiter.attempts("conc-red:mixed") == 10
            assert 1 <= await RateLimiter.available_in("conc-red:mixed") <= 30
    finally:
        try:
            await _cleanup_redis_prefix(driver, prefix)
        except (ConnectionError, TimeoutError, OSError, RedisError):
            pass
        finally:
            await app.shutdown()


async def test_rate_limiter_fake_concurrent_contextvar_and_multi_app_isolation() -> None:
    async def worker(worker_id: int) -> tuple[int, int]:
        with RateLimiter.fake() as fake:
            for _ in range(worker_id + 1):
                await RateLimiter.increment("worker-key", decay_seconds=10)
            used = await RateLimiter.attempts("worker-key")
            fake.advance(10)
            after_expire = await RateLimiter.attempts("worker-key")
            return used, after_expire

    outputs = await asyncio.gather(*(worker(i) for i in range(20)))
    assert outputs == [(i + 1, 0) for i in range(20)]
    assert RateLimiter.is_faked() is False

    app_a = Application(
        config={"cache": {"default": "memory", "stores": {"memory": {"driver": "memory"}}}},
        auto_discover_providers=False,
        auto_discover_packages=False,
    )
    app_b = Application(
        config={"cache": {"default": "memory", "stores": {"memory": {"driver": "memory"}}}},
        auto_discover_providers=False,
        auto_discover_packages=False,
    )

    async def app_task(target: Application, amount: int) -> int:
        with bind_container(target.container):
            mgr = target.container.resolve(RateLimiterManager)
            await asyncio.sleep(0)
            return await mgr.increment("shared", amount=amount)

    try:
        res_a, res_b = await asyncio.gather(app_task(app_a, 3), app_task(app_b, 7))
        assert (res_a, res_b) == (3, 7)
    finally:
        await app_a.shutdown()
        await app_b.shutdown()
