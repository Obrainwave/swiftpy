from __future__ import annotations

import asyncio
import inspect
import logging
from abc import ABC, abstractmethod
from collections.abc import AsyncGenerator, Awaitable, Callable
from contextlib import asynccontextmanager
from typing import Any

logger = logging.getLogger("swiftpy.cache")

_SENTINEL = object()


def _coerce_counter_int(value: Any, *, action: str) -> int:
    """Strictly convert a cached counter value to ``int``, rejecting booleans."""
    if isinstance(value, bool):
        raise TypeError(f"Cannot {action} non-numeric cached value of type bool")
    if isinstance(value, int):
        return value
    if isinstance(value, str):
        try:
            return int(value)
        except ValueError as exc:
            raise TypeError(
                f"Cannot {action} non-numeric cached value of type str"
            ) from exc
    raise TypeError(
        f"Cannot {action} non-numeric cached value of type {type(value).__name__}"
    )


class _LockWithRef:
    __slots__ = ("lock", "refs")

    def __init__(self) -> None:
        self.lock = asyncio.Lock()
        self.refs = 0


class CacheDriver(ABC):
    """
    Abstract base class defining the contract for all SwiftPY cache drivers.
    """

    def __init__(self) -> None:
        self._remember_locks: dict[str, _LockWithRef] = {}
        self._meta_lock = asyncio.Lock()

    @abstractmethod
    async def get(self, key: str, default: Any = None) -> Any:
        """
        Retrieve an item from the cache by key.

        If the item does not exist or has expired, return the default value.
        """
        ...

    @abstractmethod
    async def set(
        self,
        key: str,
        value: Any,
        ttl: float | None = None,
    ) -> bool:
        """
        Store an item in the cache with an optional TTL in seconds.
        """
        ...

    @abstractmethod
    async def forget(self, key: str) -> bool:
        """
        Remove an item from the cache.

        Returns True if the item was removed, False if it did not exist.
        """
        ...

    @abstractmethod
    async def has(self, key: str) -> bool:
        """
        Determine if an item exists in the cache and has not expired.
        """
        ...

    @abstractmethod
    async def flush(self) -> bool:
        """
        Remove all items from the cache driver.
        """
        ...

    async def pull(self, key: str, default: Any = None) -> Any:
        """
        Retrieve an item from the cache and delete it.
        """
        value = await self.get(key, _SENTINEL)
        if value is _SENTINEL:
            return default
        await self.forget(key)
        return value

    async def add(
        self,
        key: str,
        value: Any,
        ttl: float | None = None,
    ) -> bool:
        """
        Store an item in the cache if the key does not already exist.

        Returns True if the item was added, False otherwise.
        """
        if await self.has(key):
            return False
        return await self.set(key, value, ttl)

    def _ensure_lock_state(self) -> tuple[dict[str, _LockWithRef], asyncio.Lock]:
        """Lazily initialize lock state for subclasses that omit ``super().__init__()``."""
        locks: dict[str, _LockWithRef] | None = getattr(self, "_remember_locks", None)
        if locks is None:
            locks = {}
            self._remember_locks = locks
        meta_lock: asyncio.Lock | None = getattr(self, "_meta_lock", None)
        if meta_lock is None:
            meta_lock = asyncio.Lock()
            self._meta_lock = meta_lock
        return locks, meta_lock

    async def increment(
        self, key: str, value: int = 1, ttl: float | None = None
    ) -> int:
        """
        Increment the value of an item in the cache.

        If the key does not exist, it is initialized to the given value with optional TTL.
        """
        current = await self.get(key, _SENTINEL)
        is_new = current is _SENTINEL
        base = 0 if is_new else _coerce_counter_int(current, action="increment")
        new_value = base + value
        await self.set(key, new_value, ttl if is_new else None)
        return new_value

    async def decrement(
        self, key: str, value: int = 1, ttl: float | None = None
    ) -> int:
        """
        Decrement the value of an item in the cache.
        """
        return await self.increment(key, -value, ttl)

    async def ttl(self, key: str) -> float | None:
        """
        Return remaining time-to-live in seconds for an expiring cache key, or ``None``
        if the key does not exist, has expired, has no expiry, or TTL inspection is unsupported.
        """
        return None

    async def _atomic_increment_window(
        self,
        key: str,
        amount: int = 1,
        ttl: float | None = None,
    ) -> int:
        """
        Atomically increment a rate-limiter window counter, initializing or healing
        its window TTL without altering generic ``increment()`` permanent-key semantics.
        """
        return await self.increment(key, value=amount, ttl=ttl)

    async def _atomic_increment_if_below(
        self,
        key: str,
        max_value: int,
        amount: int = 1,
        ttl: float | None = None,
    ) -> tuple[bool, int]:
        """
        Atomically increment ``key`` by ``amount`` only if its current numeric count
        is strictly less than ``max_value``.
        """
        async with self._acquire_key_lock(key, raise_on_timeout=True):
            current = await self.get(key, _SENTINEL)
            is_new = current is _SENTINEL
            base = 0 if is_new else _coerce_counter_int(current, action="increment")
            remaining: float | None = None
            if not is_new:
                remaining = await self.ttl(key)
                if remaining is not None and remaining <= 0.0:
                    await self.forget(key)
                    is_new = True
                    base = 0
                    remaining = None
                elif remaining is None and not await self.has(key):
                    is_new = True
                    base = 0
                    remaining = None

            effective_base = max(0, base)
            if effective_base >= max_value:
                return False, effective_base

            new_value = effective_base + amount
            next_ttl = (
                ttl
                if (is_new or (remaining is None and ttl is not None and ttl > 0.0))
                else remaining
            )
            await self.set(key, new_value, next_ttl)
            return True, new_value

    async def _atomic_clamped_decrement(self, key: str, amount: int = 1) -> int:
        """
        Atomically decrement ``key`` by ``amount``, clamping at ``0`` and deleting
        the entry when the counter reaches zero.
        """
        async with self._acquire_key_lock(key, raise_on_timeout=True):
            current = await self.get(key, _SENTINEL)
            if current is _SENTINEL:
                return 0
            base = _coerce_counter_int(current, action="decrement")
            remaining = await self.ttl(key)
            if remaining is not None and remaining <= 0.0:
                await self.forget(key)
                return 0
            if remaining is None and not await self.has(key):
                return 0
            if base <= amount:
                await self.forget(key)
                return 0
            new_value = base - amount
            await self.set(key, new_value, remaining)
            return new_value

    @asynccontextmanager
    async def _acquire_key_lock(
        self,
        key: str,
        lock_timeout: float = 10.0,
        *,
        raise_on_timeout: bool = False,
    ) -> AsyncGenerator[bool, None]:
        """Acquire an in-process per-key lock with reference-counted cleanup."""
        locks, meta_lock = self._ensure_lock_state()
        async with meta_lock:
            if key not in locks:
                locks[key] = _LockWithRef()
            entry = locks[key]
            entry.refs += 1

        acquired = False
        try:
            if lock_timeout <= 0:
                if not entry.lock.locked():
                    await entry.lock.acquire()
                    acquired = True
            else:
                try:
                    await asyncio.wait_for(
                        entry.lock.acquire(), timeout=float(lock_timeout)
                    )
                    acquired = True
                except TimeoutError:
                    acquired = False

            if not acquired and raise_on_timeout:
                raise TimeoutError(
                    f"Timed out waiting to acquire cache key lock for '{key}'"
                )

            yield acquired
        finally:
            if acquired:
                entry.lock.release()
            async with meta_lock:
                entry.refs -= 1
                if entry.refs <= 0:
                    locks.pop(key, None)

    async def remember(
        self,
        key: str,
        ttl: float | None,
        callback: Callable[[], Any] | Callable[[], Awaitable[Any]],
        lock_timeout: float = 10.0,
    ) -> Any:
        """
        Get an item from the cache, or execute the given callback and store the result.

        Includes stampede protection via per-key locking so that concurrent
        requests for a missing key execute the callback exactly once.
        If lock acquisition times out, computes the value without caching and logs a warning.
        """
        # Fast path check
        cached = await self.get(key, _SENTINEL)
        if cached is not _SENTINEL:
            return cached

        async with self._acquire_key_lock(key, lock_timeout=lock_timeout) as acquired:
            if not acquired:
                logger.warning(
                    "Cache lock timed out waiting for key '%s'; computing value directly without caching",
                    key,
                )
                if inspect.iscoroutinefunction(callback):
                    return await callback()
                res = callback()
                return await res if inspect.isawaitable(res) else res

            # Double-checked locking
            cached = await self.get(key, _SENTINEL)
            if cached is not _SENTINEL:
                return cached

            # Execute callback (supporting both synchronous and asynchronous callables)
            if inspect.iscoroutinefunction(callback):
                result = await callback()
            else:
                res = callback()
                if inspect.isawaitable(res):
                    result = await res
                else:
                    result = res

            await self.set(key, result, ttl)
            return result

    async def close(self) -> None:
        """
        Close any underlying resources, connections, or pools held by the driver.
        """
