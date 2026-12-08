from __future__ import annotations

from typing import Any, assert_type

from swiftpy import (
    Cache,
    CacheDriver,
    RateLimiter,
    RateLimiterFake,
    RateLimiterManager,
    rate_limiter,
)


async def _verify_v050_rate_limiter_static_types(
    cache_mgr: Cache,
    driver: CacheDriver,
    mgr: RateLimiterManager,
) -> None:
    _ttl_cache = assert_type(await cache_mgr.ttl("k"), float | None)
    _ttl_driver = assert_type(await driver.ttl("k"), float | None)

    def sync_void() -> None:
        return None

    async def async_void() -> None:
        return None

    def sync_str() -> str:
        return "sent"

    async def async_int() -> int:
        return 42

    def sync_dict() -> dict[str, int]:
        return {"count": 1}

    def sync_optional() -> str | None:
        return "maybe"

    async def async_list() -> list[str]:
        return ["ok"]

    def any_cb() -> Any:
        return {"ok": True}

    _a1 = assert_type(await RateLimiter.attempt("k", 5, sync_void), bool)
    _a2 = assert_type(await RateLimiter.attempt("k", 5, async_void), bool)
    _a3 = assert_type(await RateLimiter.attempt("k", 5, sync_str, decay_seconds=120), str | bool)
    _a4 = assert_type(await RateLimiter.attempt("k", 5, async_int, decay_seconds=120), int | bool)
    _a5 = assert_type(await RateLimiter.attempt("k", 5, sync_dict), dict[str, int] | bool)
    _a6 = assert_type(await RateLimiter.attempt("k", 5, async_list), list[str] | bool)
    _a7 = assert_type(await RateLimiter.attempt("k", 5, sync_optional), str | None | bool)
    _a8: Any = await RateLimiter.attempt("k", 5, any_cb)
    if not isinstance(_a5, bool):
        _narrowed_dict = assert_type(_a5, dict[str, int])
        _ = _narrowed_dict["count"]

    _m1 = assert_type(await mgr.attempt("k", 5, sync_void), bool)
    _m2 = assert_type(await mgr.attempt("k", 5, async_void), bool)
    _m3 = assert_type(await mgr.attempt("k", 5, sync_dict), dict[str, int] | bool)
    _m4 = assert_type(await mgr.attempt("k", 5, async_int), int | bool)
    _m_tma = assert_type(await mgr.too_many_attempts("k", 5), bool)
    _m_inc = assert_type(await mgr.increment("k", decay_seconds=60, amount=2), int)
    _m_hit = assert_type(await mgr.hit("k"), int)
    _m_dec = assert_type(await mgr.decrement("k"), int)
    _m_att = assert_type(await mgr.attempts("k"), int)
    _m_rem = assert_type(await mgr.remaining("k", 5), int)
    _m_ret = assert_type(await mgr.retries_left("k", 5), int)
    _m_avl = assert_type(await mgr.available_in("k"), int)
    _m_rst = assert_type(await mgr.reset_attempts("k"), bool)
    _m_clr = assert_type(await mgr.clear("k"), None)
    _m_store = assert_type(mgr.store("redis"), RateLimiterManager)
    _m_prefix = assert_type(mgr.prefix, str)
    _m_drv = assert_type(mgr.resolve_driver(), CacheDriver)

    _tma = assert_type(await RateLimiter.too_many_attempts("k", 5), bool)
    _inc = assert_type(await RateLimiter.increment("k", amount=5), int)
    _hit = assert_type(await RateLimiter.hit("k"), int)
    _dec = assert_type(await RateLimiter.decrement("k"), int)
    _att = assert_type(await RateLimiter.attempts("k"), int)
    _rem = assert_type(await RateLimiter.remaining("k", 5), int)
    _ret = assert_type(await RateLimiter.retries_left("k", 5), int)
    _avl = assert_type(await RateLimiter.available_in("k"), int)
    _rst = assert_type(await RateLimiter.reset_attempts("k"), bool)
    _clr = assert_type(await RateLimiter.clear("k"), None)

    _store = assert_type(RateLimiter.store("redis"), RateLimiterManager)
    _store_chained = assert_type(RateLimiter.store("redis").store("memory"), RateLimiterManager)
    _store_default = assert_type(RateLimiter.store(None), RateLimiterManager)
    _store_att = assert_type(await RateLimiter.store("redis").attempt("k", 5, sync_str), str | bool)
    _store_inc = assert_type(await RateLimiter.store("redis").increment("k", amount=2), int)
    _helper = assert_type(rate_limiter(), RateLimiterManager)
    _helper_store = assert_type(rate_limiter("redis"), RateLimiterManager)

    with RateLimiter.fake(store=None, prefix=None) as fake:
        _fk = assert_type(fake, RateLimiterFake)
        _f_adv = assert_type(fake.advance(10), RateLimiterFake)
        _f_trv = assert_type(fake.travel(5), RateLimiterFake)
        _f_rst = assert_type(fake.reset(), None)
        _f_a1 = assert_type(await fake.attempt("k", 5, sync_void), bool)
        _f_a2 = assert_type(await fake.attempt("k", 5, async_int), int | bool)
        _f_a3 = assert_type(await fake.attempt("k", 5, sync_dict), dict[str, int] | bool)
        _ = (_fk, _f_adv, _f_trv, _f_rst, _f_a1, _f_a2, _f_a3)

    _ = (
        _ttl_cache,
        _ttl_driver,
        _a1,
        _a2,
        _a3,
        _a4,
        _a5,
        _a6,
        _a7,
        _a8,
        _m1,
        _m2,
        _m3,
        _m4,
        _m_tma,
        _m_inc,
        _m_hit,
        _m_dec,
        _m_att,
        _m_rem,
        _m_ret,
        _m_avl,
        _m_rst,
        _m_clr,
        _m_store,
        _m_prefix,
        _m_drv,
        _tma,
        _inc,
        _hit,
        _dec,
        _att,
        _rem,
        _ret,
        _avl,
        _rst,
        _clr,
        _store,
        _store_chained,
        _store_default,
        _store_att,
        _store_inc,
        _helper,
        _helper_store,
    )
