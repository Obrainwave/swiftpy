from __future__ import annotations

import asyncio
import inspect
import json
import logging
import math
import time
import uuid
from abc import ABC, abstractmethod
from collections.abc import Awaitable, Callable
from datetime import date, datetime
from datetime import time as dt_time
from decimal import Decimal
from enum import Enum
from typing import Any
from uuid import UUID

import redis.asyncio as aioredis
from redis.commands.core import AsyncScript
from redis.exceptions import RedisError, ResponseError

from swiftpy.cache.driver import _SENTINEL, CacheDriver
from swiftpy.support.redis_config import resolve_redis_params

logger = logging.getLogger("swiftpy.cache")

_INCR_WITH_TTL_LUA = """
local existed = redis.call('exists', KEYS[1])
local current = redis.call('incrby', KEYS[1], ARGV[1])
local ttl = tonumber(ARGV[2])
if existed == 0 and ttl and ttl > 0 then
    redis.call('pexpire', KEYS[1], math.max(1, math.ceil(ttl * 1000)))
end
return current
"""

_INCR_WINDOW_LUA = """
local existed = redis.call('exists', KEYS[1])
local current = redis.call('incrby', KEYS[1], ARGV[1])
local ttl = tonumber(ARGV[2])
if ttl and ttl > 0 and (existed == 0 or redis.call('pttl', KEYS[1]) == -1) then
    redis.call('pexpire', KEYS[1], math.max(1, math.ceil(ttl * 1000)))
end
return current
"""

_INCR_IF_BELOW_LUA = """
local raw = redis.call('get', KEYS[1])
local current = 0
local was_negative = false
if raw then
    if not string.match(raw, '^-?%d+$') then
        return redis.error_reply('ERR SWIFTPY_NON_NUMERIC value is not an integer or out of range')
    end
    current = tonumber(raw)
    if not current then
        return redis.error_reply('ERR SWIFTPY_NON_NUMERIC value is not an integer or out of range')
    end
    if current < 0 then
        current = 0
        was_negative = true
    end
end
local max_val = tonumber(ARGV[1])
if current >= max_val then
    return {0, current}
end
local amount = tonumber(ARGV[2])
local ttl = tonumber(ARGV[3])
if not raw and ttl and ttl <= 0 then
    return {1, amount}
end
local updated
if was_negative then
    local pttl = redis.call('pttl', KEYS[1])
    updated = amount
    if pttl > 0 then
        redis.call('set', KEYS[1], tostring(updated), 'PX', pttl)
    elseif ttl and ttl > 0 then
        redis.call('set', KEYS[1], tostring(updated), 'PX', math.max(1, math.ceil(ttl * 1000)))
    else
        redis.call('set', KEYS[1], tostring(updated))
    end
    return {1, updated}
end
updated = redis.call('incrby', KEYS[1], amount)
if ttl and ttl > 0 and (not raw or redis.call('pttl', KEYS[1]) == -1) then
    redis.call('pexpire', KEYS[1], math.max(1, math.ceil(ttl * 1000)))
end
return {1, updated}
"""

_CLAMPED_DECR_LUA = """
local raw = redis.call('get', KEYS[1])
if not raw then
    return 0
end
if not string.match(raw, '^-?%d+$') then
    return redis.error_reply('ERR SWIFTPY_NON_NUMERIC value is not an integer or out of range')
end
local current = tonumber(raw)
if not current then
    return redis.error_reply('ERR SWIFTPY_NON_NUMERIC value is not an integer or out of range')
end
local amount = tonumber(ARGV[1])
if current <= amount then
    redis.call('del', KEYS[1])
    return 0
end
return redis.call('decrby', KEYS[1], amount)
"""

_RELEASE_LOCK_LUA = (
    "if redis.call('get', KEYS[1]) == ARGV[1] then "
    "return redis.call('del', KEYS[1]) "
    "else return 0 end"
)


def _is_non_numeric_response_error(exc: ResponseError) -> bool:
    """Return True only when a Redis ResponseError indicates non-numeric/wrongtype data."""
    if type(exc) is not ResponseError:
        return False
    msg = str(exc)
    return (
        "SWIFTPY_NON_NUMERIC" in msg
        or "WRONGTYPE" in msg
        or "not an integer" in msg
        or "out of range" in msg
    )


class CacheSerializer(ABC):
    """Abstract interface for pluggable cache serializers."""

    @abstractmethod
    def serialize(self, value: Any) -> str:
        """Convert a Python value into a string representation for caching."""
        ...

    @abstractmethod
    def deserialize(self, raw: str) -> Any:
        """Reconstruct a Python value from its cached string representation."""
        ...


def _cache_json_default(obj: Any) -> Any:
    if isinstance(obj, (bytes, bytearray, memoryview)):
        raise TypeError(f"Object of type {type(obj).__name__} is not JSON serializable")
    if isinstance(obj, datetime):
        return {"__swiftpy_type__": "datetime", "val": obj.isoformat()}
    if isinstance(obj, date):
        return {"__swiftpy_type__": "date", "val": obj.isoformat()}
    if isinstance(obj, dt_time):
        return {"__swiftpy_type__": "time", "val": obj.isoformat()}
    if isinstance(obj, UUID):
        return {"__swiftpy_type__": "uuid", "val": str(obj)}
    if isinstance(obj, Decimal):
        return {"__swiftpy_type__": "decimal", "val": str(obj)}
    if isinstance(obj, Enum):
        return obj.value
    if hasattr(obj, "to_dict") and callable(obj.to_dict):
        raw_dict = obj.to_dict()
        if isinstance(raw_dict, dict):
            hidden = set(getattr(obj, "__hidden__", ()) or ())
            if hidden:
                return {k: v for k, v in raw_dict.items() if k not in hidden}
            return raw_dict
        return raw_dict
    raise TypeError(f"Object of type {type(obj).__name__} is not JSON serializable")


def _cache_json_object_hook(dct: dict[str, Any]) -> Any:
    if "__swiftpy_type__" in dct and "val" in dct and len(dct) == 2:
        t = dct["__swiftpy_type__"]
        v = dct["val"]
        if t == "datetime":
            return datetime.fromisoformat(v)
        if t == "date":
            return date.fromisoformat(v)
        if t == "time":
            return dt_time.fromisoformat(v)
        if t == "uuid":
            return UUID(v)
        if t == "decimal":
            return Decimal(v)
    return dct


class JsonCacheSerializer(CacheSerializer):
    """Default JSON serializer supporting datetime, UUID, Decimal, and models."""

    def serialize(self, value: Any) -> str:
        return json.dumps(
            value,
            default=_cache_json_default,
            ensure_ascii=False,
            separators=(",", ":"),
        )

    def deserialize(self, raw: str) -> Any:
        return json.loads(raw, object_hook=_cache_json_object_hook)


class RedisDriver(CacheDriver):
    """
    Redis cache driver utilizing redis.asyncio connection pooling.
    """

    def __init__(
        self,
        redis_client: aioredis.Redis | None = None,
        connection_pool: aioredis.ConnectionPool | None = None,
        redis_url: str | None = None,
        host: str | None = None,
        port: int | None = None,
        password: str | None = None,
        database: int = 0,
        prefix: str = "swiftpy_cache:",
        default_ttl: float | None = None,
        max_connections: int | None = None,
        timeout: float = 30.0,
        serializer: CacheSerializer | None = None,
    ) -> None:
        super().__init__()
        self._client = redis_client
        self._pool = connection_pool
        self._redis_url = redis_url
        self.host = host
        self.port = port
        self.password = password
        self.database = database
        self.prefix = prefix
        self.default_ttl = default_ttl
        self.serializer = (
            serializer if serializer is not None else JsonCacheSerializer()
        )
        self.max_connections = max_connections
        self.timeout = timeout
        self._owns_client = redis_client is None
        self._owns_pool = connection_pool is None and redis_client is None
        self._client_lock = asyncio.Lock()
        self._scripts: dict[str, AsyncScript] = {}
        self._scripts_client: aioredis.Redis | None = None

    async def _eval_script(
        self,
        client: aioredis.Redis,
        script_name: str,
        script_source: str,
        keys: list[str],
        args: list[Any],
    ) -> Any:
        """Execute a Redis Lua script via cached EVALSHA when supported by the client."""
        register_fn = getattr(client, "register_script", None)
        if callable(register_fn):
            if self._scripts_client is not client:
                self._scripts.clear()
                self._scripts_client = client
            script = self._scripts.get(script_name)
            if script is None:
                script = client.register_script(script_source)
                self._scripts[script_name] = script
            return await script(keys=keys, args=args)
        return await client.eval(script_source, len(keys), *keys, *args)

    async def get_client(self) -> aioredis.Redis:
        """Lazily initialize and return the async Redis client."""
        if self._client is not None:
            return self._client
        async with self._client_lock:
            if self._client is not None:
                return self._client
            if self._redis_url:
                self._client = aioredis.from_url(
                    self._redis_url,
                    decode_responses=True,
                )
            else:
                if self._pool is None:
                    params = resolve_redis_params(
                        section="cache",
                        host=self.host,
                        port=self.port,
                        password=self.password,
                        database=self.database,
                    )
                    max_conns = self.max_connections or 50

                    self._pool = aioredis.BlockingConnectionPool(
                        host=params["host"],
                        port=params["port"],
                        db=params["database"],
                        password=params["password"] or None,
                        decode_responses=True,
                        max_connections=max_conns,
                        timeout=self.timeout,
                    )
                self._client = aioredis.Redis(
                    connection_pool=self._pool,
                    decode_responses=True,
                )
            self._owns_client = True
            return self._client

    def _prefixed_key(self, key: str) -> str:
        return f"{self.prefix}{key}"

    def _serialize(self, value: Any) -> str:
        return self.serializer.serialize(value)

    def _deserialize(self, raw: str | bytes | None, default: Any) -> Any:
        if raw is None:
            return default
        if isinstance(raw, bytes):
            raw = raw.decode("utf-8")
        try:
            return self.serializer.deserialize(raw)
        except (json.JSONDecodeError, TypeError, ValueError):
            return raw

    async def get(self, key: str, default: Any = None) -> Any:
        client = await self.get_client()
        raw = await client.get(self._prefixed_key(key))
        return self._deserialize(raw, default)

    async def set(
        self,
        key: str,
        value: Any,
        ttl: float | None = None,
    ) -> bool:
        client = await self.get_client()
        full_key = self._prefixed_key(key)
        effective_ttl = ttl if ttl is not None else self.default_ttl

        if effective_ttl is not None and effective_ttl <= 0:
            await client.delete(full_key)
            return True

        serialized = self._serialize(value)
        if effective_ttl is not None:
            if isinstance(effective_ttl, float) and not effective_ttl.is_integer():
                await client.set(
                    full_key, serialized, px=max(1, math.ceil(effective_ttl * 1000))
                )
            else:
                await client.set(full_key, serialized, ex=int(effective_ttl))
        else:
            await client.set(full_key, serialized)

        return True

    async def forget(self, key: str) -> bool:
        client = await self.get_client()
        count = await client.delete(self._prefixed_key(key))
        return count > 0

    async def has(self, key: str) -> bool:
        client = await self.get_client()
        count = await client.exists(self._prefixed_key(key))
        return count > 0

    async def flush(self) -> bool:
        client = await self.get_client()
        pattern = f"{self.prefix}*"
        batch: list[str] = []
        async for key in client.scan_iter(match=pattern, count=500):
            batch.append(key.decode("utf-8") if isinstance(key, bytes) else str(key))
            if len(batch) >= 500:
                await client.unlink(*batch)
                batch.clear()

        if batch:
            await client.unlink(*batch)
        return True

    async def add(
        self,
        key: str,
        value: Any,
        ttl: float | None = None,
    ) -> bool:
        client = await self.get_client()
        full_key = self._prefixed_key(key)
        effective_ttl = ttl if ttl is not None else self.default_ttl

        if effective_ttl is not None and effective_ttl <= 0:
            exists = await client.exists(full_key)
            return not bool(exists)

        serialized = self._serialize(value)
        if effective_ttl is not None:
            if isinstance(effective_ttl, float) and not effective_ttl.is_integer():
                res = await client.set(
                    full_key,
                    serialized,
                    px=max(1, math.ceil(effective_ttl * 1000)),
                    nx=True,
                )
            else:
                res = await client.set(
                    full_key,
                    serialized,
                    ex=int(effective_ttl),
                    nx=True,
                )
        else:
            res = await client.set(full_key, serialized, nx=True)

        return bool(res)

    async def increment(
        self, key: str, value: int = 1, ttl: float | None = None
    ) -> int:
        client = await self.get_client()
        full_key = self._prefixed_key(key)
        effective_ttl = ttl if ttl is not None else self.default_ttl
        try:
            if effective_ttl is not None and effective_ttl > 0:
                res = await self._eval_script(
                    client,
                    "incr_with_ttl",
                    _INCR_WITH_TTL_LUA,
                    [full_key],
                    [value, effective_ttl],
                )
                return int(res)
            new_val = await client.incrby(full_key, value)
            return new_val
        except ResponseError as exc:
            if _is_non_numeric_response_error(exc):
                raise TypeError(
                    f"Cannot increment non-numeric cached value: {exc}"
                ) from exc
            raise

    async def decrement(
        self, key: str, value: int = 1, ttl: float | None = None
    ) -> int:
        return await self.increment(key, -value, ttl)

    async def ttl(self, key: str) -> float | None:
        client = await self.get_client()
        raw_pttl = await client.pttl(self._prefixed_key(key))
        if raw_pttl <= 0:
            return None
        return raw_pttl / 1000.0

    async def _atomic_increment_window(
        self,
        key: str,
        amount: int = 1,
        ttl: float | None = None,
    ) -> int:
        client = await self.get_client()
        full_key = self._prefixed_key(key)
        effective_ttl = ttl if ttl is not None else self.default_ttl
        try:
            if effective_ttl is not None and effective_ttl > 0:
                res = await self._eval_script(
                    client,
                    "incr_window",
                    _INCR_WINDOW_LUA,
                    [full_key],
                    [amount, effective_ttl],
                )
                return int(res)
            new_val = await client.incrby(full_key, amount)
            return new_val
        except ResponseError as exc:
            if _is_non_numeric_response_error(exc):
                raise TypeError(
                    f"Cannot increment non-numeric cached value: {exc}"
                ) from exc
            raise

    async def _atomic_increment_if_below(
        self,
        key: str,
        max_value: int,
        amount: int = 1,
        ttl: float | None = None,
    ) -> tuple[bool, int]:
        client = await self.get_client()
        full_key = self._prefixed_key(key)
        effective_ttl = ttl if ttl is not None else self.default_ttl
        ttl_arg = repr(float(effective_ttl)) if effective_ttl is not None else ""
        try:
            res = await self._eval_script(
                client,
                "incr_if_below",
                _INCR_IF_BELOW_LUA,
                [full_key],
                [str(max_value), str(amount), ttl_arg],
            )
            return bool(res[0]), int(res[1])
        except ResponseError as exc:
            if _is_non_numeric_response_error(exc):
                raise TypeError(
                    f"Cannot increment non-numeric cached value: {exc}"
                ) from exc
            raise

    async def _atomic_clamped_decrement(self, key: str, amount: int = 1) -> int:
        client = await self.get_client()
        full_key = self._prefixed_key(key)
        try:
            res = await self._eval_script(
                client,
                "clamped_decr",
                _CLAMPED_DECR_LUA,
                [full_key],
                [str(amount)],
            )
            return int(res)
        except ResponseError as exc:
            if _is_non_numeric_response_error(exc):
                raise TypeError(
                    f"Cannot decrement non-numeric cached value: {exc}"
                ) from exc
            raise

    async def remember(
        self,
        key: str,
        ttl: float | None,
        callback: Callable[[], Any] | Callable[[], Awaitable[Any]],
        lock_timeout: float = 10.0,
    ) -> Any:
        """
        Get an item from Redis, or execute callback with in-process coalescing and distributed lock protection.

        Uses both per-key asyncio lock coalescing and Redis SET NX (millisecond PX expiration)
        so concurrent requests across coroutines or processes invoke callback at most once.
        Even if ``lock_timeout <= 0``, attempts a single non-blocking SET NX acquisition before falling back.
        """
        # Fast path
        cached = await self.get(key, _SENTINEL)
        if cached is not _SENTINEL:
            return cached

        async with self._acquire_key_lock(key, lock_timeout=lock_timeout) as local_acquired:
            if not local_acquired:
                logger.warning(
                    "Cache lock timed out waiting for key '%s'; computing value directly without caching",
                    key,
                )
                if inspect.iscoroutinefunction(callback):
                    return await callback()
                res = callback()
                return await res if inspect.isawaitable(res) else res

            # Re-check after winning the in-process key lock
            cached = await self.get(key, _SENTINEL)
            if cached is not _SENTINEL:
                return cached

            client = await self.get_client()
            lock_key = f"{self.prefix}lock:{key}"
            token = uuid.uuid4().hex
            lock_ttl_ms = (
                max(1, math.ceil(float(lock_timeout) * 1000))
                if lock_timeout > 0
                else 1000
            )
            deadline = time.monotonic() + max(0.0, float(lock_timeout))

            while True:
                # Try to acquire distributed lock with millisecond precision
                acquired = await client.set(
                    lock_key,
                    token,
                    px=lock_ttl_ms,
                    nx=True,
                )
                if acquired:
                    try:
                        # Double-checked locking
                        cached = await self.get(key, _SENTINEL)
                        if cached is not _SENTINEL:
                            return cached

                        if inspect.iscoroutinefunction(callback):
                            result = await callback()
                        else:
                            res = callback()
                            result = await res if inspect.isawaitable(res) else res

                        await self.set(key, result, ttl)
                        return result
                    finally:
                        try:
                            await self._eval_script(
                                client,
                                "release_lock",
                                _RELEASE_LOCK_LUA,
                                [lock_key],
                                [token],
                            )
                        except RedisError as exc:
                            logger.debug("Failed to release lock %s: %s", lock_key, exc)

                remaining = deadline - time.monotonic()
                if remaining <= 0:
                    break

                await asyncio.sleep(min(0.02, remaining))
                cached = await self.get(key, _SENTINEL)
                if cached is not _SENTINEL:
                    return cached

            # Fallback if timeout elapsed: compute directly without caching and log warning
            logger.warning(
                "Cache lock timed out waiting for key '%s'; computing value directly without caching",
                key,
            )
            if inspect.iscoroutinefunction(callback):
                return await callback()
            res = callback()
            return await res if inspect.isawaitable(res) else res

    async def close(self) -> None:
        self._scripts.clear()
        self._scripts_client = None
        if self._client is not None and self._owns_client:
            await self._client.aclose()
            self._client = None
        if self._owns_pool and self._pool is not None:
            await self._pool.disconnect()
            self._pool = None
