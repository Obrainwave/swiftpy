from __future__ import annotations

import asyncio
import copy
import heapq
import time
from collections import OrderedDict
from collections.abc import Callable
from typing import Any

from swiftpy.cache.driver import _SENTINEL, CacheDriver, _coerce_counter_int


class MemoryDriver(CacheDriver):
    """
    In-memory cache driver suitable for unit tests and local execution
    without requiring an external Redis instance.
    Includes LRU eviction when max_items is set and lazy expiry sweeping.
    """

    def __init__(
        self,
        prefix: str = "swiftpy_cache:",
        default_ttl: float | None = None,
        clock: Callable[[], float] = time.monotonic,
        max_items: int | None = 1000,
    ) -> None:
        super().__init__()
        self.prefix = prefix
        self.default_ttl = default_ttl
        self._clock = clock
        self.max_items = max_items
        self._storage: OrderedDict[str, tuple[Any, float | None]] = OrderedDict()
        self._lock = asyncio.Lock()
        self._sweep_cursor: int = 0
        self._expirations: list[tuple[float, str]] = []

    def _record_expiration(self, full_key: str, expires_at: float | None) -> None:
        """Index key expiry in a lazy min-heap with bounded periodic compaction."""
        if expires_at is None:
            return
        heapq.heappush(self._expirations, (expires_at, full_key))
        if len(self._expirations) > max(64, len(self._storage) * 4):
            self._expirations = [
                (exp, k) for k, (_, exp) in self._storage.items() if exp is not None
            ]
            heapq.heapify(self._expirations)

    def _clear_all_sync(self) -> None:
        """Clear storage and expiration heap synchronously (for fake resets/close)."""
        self._storage.clear()
        self._expirations.clear()
        self._sweep_cursor = 0

    def _sweep_expired(self, max_keys: int = 20) -> None:
        """Lazily sweep up to ``max_keys`` expired entries via the expiration min-heap."""
        if not self._storage:
            self._expirations.clear()
            self._sweep_cursor = 0
            return
        if max_keys <= 0 or not self._expirations:
            return

        now = self._clock()
        checked = 0
        while self._expirations and checked < max_keys:
            exp, k = self._expirations[0]
            if exp > now:
                break
            heapq.heappop(self._expirations)
            checked += 1
            entry = self._storage.get(k)
            if entry is not None and entry[1] is not None and entry[1] <= now:
                del self._storage[k]

        if not self._storage:
            self._expirations.clear()
            self._sweep_cursor = 0

    def _prefixed_key(self, key: str) -> str:
        return f"{self.prefix}{key}"

    async def get(self, key: str, default: Any = None) -> Any:
        full_key = self._prefixed_key(key)
        raw_val: Any = _SENTINEL
        async with self._lock:
            if full_key in self._storage:
                value, expires_at = self._storage[full_key]
                if expires_at is not None and self._clock() >= expires_at:
                    del self._storage[full_key]
                else:
                    self._storage.move_to_end(full_key)
                    raw_val = value

        if raw_val is _SENTINEL:
            return default
        return copy.deepcopy(raw_val)

    async def set(
        self,
        key: str,
        value: Any,
        ttl: float | None = None,
    ) -> bool:
        full_key = self._prefixed_key(key)
        effective_ttl = ttl if ttl is not None else self.default_ttl
        val_to_store = copy.deepcopy(value)

        async with self._lock:
            self._sweep_expired()
            if effective_ttl is not None and effective_ttl <= 0:
                self._storage.pop(full_key, None)
                return True

            expires_at = (
                self._clock() + effective_ttl if effective_ttl is not None else None
            )
            self._storage[full_key] = (val_to_store, expires_at)
            self._storage.move_to_end(full_key)
            self._record_expiration(full_key, expires_at)
            if self.max_items is not None and len(self._storage) > self.max_items:
                self._storage.popitem(last=False)
            return True

    async def forget(self, key: str) -> bool:
        full_key = self._prefixed_key(key)
        async with self._lock:
            if full_key in self._storage:
                del self._storage[full_key]
                return True
            return False

    async def has(self, key: str) -> bool:
        return await self.get(key, _SENTINEL) is not _SENTINEL

    async def flush(self) -> bool:
        async with self._lock:
            if not self.prefix:
                self._clear_all_sync()
            else:
                keys_to_delete = [k for k in self._storage if k.startswith(self.prefix)]
                for k in keys_to_delete:
                    del self._storage[k]
                if not self._storage:
                    self._expirations.clear()
                    self._sweep_cursor = 0
            return True

    async def add(
        self,
        key: str,
        value: Any,
        ttl: float | None = None,
    ) -> bool:
        full_key = self._prefixed_key(key)
        effective_ttl = ttl if ttl is not None else self.default_ttl
        val_to_store = copy.deepcopy(value)

        async with self._lock:
            self._sweep_expired()
            if full_key in self._storage:
                _, expires_at = self._storage[full_key]
                if expires_at is None or self._clock() < expires_at:
                    return False
                # Expired key can be replaced
                del self._storage[full_key]

            if effective_ttl is not None and effective_ttl <= 0:
                return True

            expires_at = (
                self._clock() + effective_ttl if effective_ttl is not None else None
            )
            self._storage[full_key] = (val_to_store, expires_at)
            self._storage.move_to_end(full_key)
            self._record_expiration(full_key, expires_at)
            if self.max_items is not None and len(self._storage) > self.max_items:
                self._storage.popitem(last=False)
            return True

    async def increment(
        self, key: str, value: int = 1, ttl: float | None = None
    ) -> int:
        full_key = self._prefixed_key(key)
        effective_ttl = ttl if ttl is not None else self.default_ttl
        async with self._lock:
            self._sweep_expired()
            current: int = 0
            expires_at: float | None = None
            is_new = True

            if full_key in self._storage:
                stored_val, stored_exp = self._storage[full_key]
                if stored_exp is None or self._clock() < stored_exp:
                    current = _coerce_counter_int(stored_val, action="increment")
                    expires_at = stored_exp
                    is_new = False
                else:
                    del self._storage[full_key]

            if is_new and effective_ttl is not None and effective_ttl > 0:
                expires_at = self._clock() + effective_ttl

            new_value = current + value
            self._storage[full_key] = (new_value, expires_at)
            self._storage.move_to_end(full_key)
            self._record_expiration(full_key, expires_at)
            if self.max_items is not None and len(self._storage) > self.max_items:
                self._storage.popitem(last=False)
            return new_value

    async def ttl(self, key: str) -> float | None:
        full_key = self._prefixed_key(key)
        async with self._lock:
            if full_key not in self._storage:
                return None
            _, expires_at = self._storage[full_key]
            if expires_at is None:
                return None
            remaining = expires_at - self._clock()
            if remaining <= 0.0:
                del self._storage[full_key]
                return None
            return remaining

    async def _atomic_increment_window(
        self,
        key: str,
        amount: int = 1,
        ttl: float | None = None,
    ) -> int:
        full_key = self._prefixed_key(key)
        effective_ttl = ttl if ttl is not None else self.default_ttl
        async with self._lock:
            self._sweep_expired()
            current: int = 0
            expires_at: float | None = None
            is_new = True

            if full_key in self._storage:
                stored_val, stored_exp = self._storage[full_key]
                if stored_exp is None or self._clock() < stored_exp:
                    current = _coerce_counter_int(stored_val, action="increment")
                    expires_at = stored_exp
                    is_new = False
                else:
                    del self._storage[full_key]

            if (is_new or expires_at is None) and effective_ttl is not None and effective_ttl > 0:
                expires_at = self._clock() + effective_ttl

            new_value = current + amount
            self._storage[full_key] = (new_value, expires_at)
            self._storage.move_to_end(full_key)
            self._record_expiration(full_key, expires_at)
            if self.max_items is not None and len(self._storage) > self.max_items:
                self._storage.popitem(last=False)
            return new_value

    async def _atomic_increment_if_below(
        self,
        key: str,
        max_value: int,
        amount: int = 1,
        ttl: float | None = None,
    ) -> tuple[bool, int]:
        full_key = self._prefixed_key(key)
        effective_ttl = ttl if ttl is not None else self.default_ttl
        async with self._lock:
            self._sweep_expired()
            current = 0
            expires_at: float | None = None
            is_new = True

            if full_key in self._storage:
                stored_val, stored_exp = self._storage[full_key]
                if stored_exp is None or self._clock() < stored_exp:
                    current = _coerce_counter_int(stored_val, action="increment")
                    expires_at = stored_exp
                    is_new = False
                else:
                    del self._storage[full_key]

            effective_current = max(0, current)
            if effective_current >= max_value:
                return False, effective_current

            if is_new and effective_ttl is not None:
                if effective_ttl <= 0.0:
                    return True, effective_current + amount
                expires_at = self._clock() + effective_ttl
            elif not is_new and expires_at is None and effective_ttl is not None and effective_ttl > 0.0:
                expires_at = self._clock() + effective_ttl

            new_value = effective_current + amount
            self._storage[full_key] = (new_value, expires_at)
            self._storage.move_to_end(full_key)
            self._record_expiration(full_key, expires_at)
            if self.max_items is not None and len(self._storage) > self.max_items:
                self._storage.popitem(last=False)
            return True, new_value

    async def _atomic_clamped_decrement(self, key: str, amount: int = 1) -> int:
        full_key = self._prefixed_key(key)
        async with self._lock:
            self._sweep_expired()
            if full_key not in self._storage:
                return 0
            stored_val, stored_exp = self._storage[full_key]
            if stored_exp is not None and self._clock() >= stored_exp:
                del self._storage[full_key]
                return 0
            current = _coerce_counter_int(stored_val, action="decrement")
            if current <= amount:
                del self._storage[full_key]
                return 0
            new_value = current - amount
            self._storage[full_key] = (new_value, stored_exp)
            self._storage.move_to_end(full_key)
            return new_value

    async def close(self) -> None:
        async with self._lock:
            self._clear_all_sync()
