"""
Cache-backed rate limiter subsystem (``RateLimiter``, ``RateLimiterManager``, ``RateLimiterFake``).
"""

from __future__ import annotations

import inspect
import math
import time
from collections.abc import Awaitable, Callable
from contextvars import ContextVar, Token
from types import TracebackType
from typing import Any, ClassVar, Self, TypeVar, overload
from weakref import WeakKeyDictionary

from swiftpy.cache.cache import Cache
from swiftpy.cache.driver import _SENTINEL, CacheDriver, _coerce_counter_int
from swiftpy.cache.drivers.memory import MemoryDriver
from swiftpy.core.config import Config, ConfigurationError
from swiftpy.core.container import Container, get_container

_R = TypeVar("_R")

_MAX_SAFE_COUNTER: int = (1 << 53) - 1
_MAX_DECAY_SECONDS: float = 1_000_000_000_000.0

_fake_var: ContextVar[RateLimiterFake | None] = ContextVar(
    "swiftpy_rate_limiter_fake", default=None
)


def _validate_key(key: object) -> str:
    if not isinstance(key, str):
        raise TypeError(
            f"Rate limiter key must be a str, got {type(key).__name__}"
        )
    if not key.strip():
        raise ValueError("Rate limiter key must not be empty or whitespace.")
    if "\x00" in key or "\r" in key or "\n" in key:
        raise ValueError(
            "Rate limiter key must not contain NUL, CR, or LF characters."
        )
    return key


def _validate_prefix(prefix: object) -> str:
    if not isinstance(prefix, str):
        raise ConfigurationError(
            f"Invalid cache.limiter_prefix: expected str, got {type(prefix).__name__}"
        )
    if "\x00" in prefix or "\r" in prefix or "\n" in prefix:
        raise ConfigurationError(
            "Invalid cache.limiter_prefix: must not contain NUL, CR, or LF characters."
        )
    return prefix


def _validate_max_attempts(max_attempts: object) -> int:
    if isinstance(max_attempts, bool) or not isinstance(max_attempts, int):
        raise TypeError(
            f"max_attempts must be an int, got {type(max_attempts).__name__}"
        )
    if max_attempts < 0 or max_attempts > _MAX_SAFE_COUNTER:
        raise ValueError(
            f"max_attempts must be between 0 and {_MAX_SAFE_COUNTER}, got {max_attempts}"
        )
    return max_attempts


def _validate_decay_seconds(decay_seconds: object) -> float:
    if isinstance(decay_seconds, bool) or not isinstance(decay_seconds, (int, float)):
        raise TypeError(
            f"decay_seconds must be int or float, got {type(decay_seconds).__name__}"
        )
    value = float(decay_seconds)
    if not math.isfinite(value) or value <= 0.0 or value > _MAX_DECAY_SECONDS:
        raise ValueError(
            f"decay_seconds must be a finite number in (0, {_MAX_DECAY_SECONDS:g}], got {decay_seconds!r}"
        )
    return value


def _validate_amount(amount: object) -> int:
    if isinstance(amount, bool) or not isinstance(amount, int):
        raise TypeError(
            f"amount must be an int, got {type(amount).__name__}"
        )
    if amount < 1 or amount > _MAX_SAFE_COUNTER:
        raise ValueError(
            f"amount must be between 1 and {_MAX_SAFE_COUNTER}, got {amount}"
        )
    return amount


def _validate_explicit_store_name(store: object) -> str | None:
    if store is None:
        return None
    if not isinstance(store, str):
        raise TypeError(
            f"Cache store name must be a str or None, got {type(store).__name__}"
        )
    if "\x00" in store or "\r" in store or "\n" in store:
        raise ValueError(
            "Cache store name must not contain NUL, CR, or LF characters."
        )
    cleaned = store.strip()
    if not cleaned:
        raise ValueError("Cache store name must not be empty or whitespace.")
    return cleaned


def _parse_stored_count(raw: object) -> int:
    if raw is None:
        return 0
    if isinstance(raw, bool):
        raise TypeError("Rate limiter counter cannot be a bool.")
    if isinstance(raw, int):
        return max(0, raw)
    if isinstance(raw, str):
        try:
            return max(0, int(raw))
        except ValueError as exc:
            raise TypeError(
                f"Rate limiter counter value {raw!r} is not an integer."
            ) from exc
    raise TypeError(
        f"Rate limiter counter must be an int or None, got {type(raw).__name__}"
    )


def _driver_supports_native_ttl(driver: CacheDriver) -> bool:
    return type(driver).ttl is not CacheDriver.ttl


async def _invoke_callback(callback: Callable[[], Any]) -> Any:
    result = callback()
    if inspect.isawaitable(result):
        result = await result
    return True if result is None else result


class RateLimiterManager:
    """
    Cache-backed fixed-window rate limiter manager.

    Isolated per ``Application`` via the DI container (with per-container isolation
    for bare ``Container`` bindings and a standalone fallback outside any container).
    """

    DEFAULT_PREFIX: ClassVar[str] = "rate_limiter:"
    _instance: ClassVar[RateLimiterManager | None] = None
    _container_instances: ClassVar[
        WeakKeyDictionary[Container, RateLimiterManager]
    ] = WeakKeyDictionary()

    def __init__(
        self,
        cache: Cache | None = None,
        config: Config | None = None,
        *,
        store: str | None = None,
        driver: CacheDriver | None = None,
        prefix: str | None = None,
        clock: Callable[[], float] | None = None,
        _fake_owner: RateLimiterFake | None = None,
    ) -> None:
        resolved_config = config
        if resolved_config is None and cache is not None:
            resolved_config = cache.config
        if resolved_config is None and (driver is None or prefix is None):
            resolved_config = self._resolve_active_config()

        self._config: Config | None = resolved_config
        self._store: str | None = _validate_explicit_store_name(store)
        self._driver: CacheDriver | None = driver
        self._clock: Callable[[], float] = clock if clock is not None else time.time
        self._fake_owner: RateLimiterFake | None = _fake_owner

        if prefix is not None:
            self._prefix: str = _validate_prefix(prefix)
        elif resolved_config is not None:
            cfg_prefix = resolved_config.get(
                "cache.limiter_prefix", self.DEFAULT_PREFIX
            )
            self._prefix = (
                self.DEFAULT_PREFIX
                if cfg_prefix is None
                else _validate_prefix(cfg_prefix)
            )
        else:
            self._prefix = self.DEFAULT_PREFIX

        self._cache: Cache | None
        self._owns_cache: bool
        if cache is not None:
            self._cache = cache
            self._owns_cache = False
        elif driver is not None:
            self._cache = None
            self._owns_cache = False
        else:
            container_cache = (
                self._resolve_container_cache() if config is None else None
            )
            if container_cache is not None:
                self._cache = container_cache
                self._owns_cache = False
            else:
                self._cache = Cache(config=resolved_config)
                self._owns_cache = True

    @staticmethod
    def _resolve_active_config() -> Config | None:
        try:
            container = get_container()
            if container.has(Config):
                return container.resolve(Config)
        except RuntimeError:
            pass
        try:
            return Config.get_instance()
        except RuntimeError:
            return None

    @staticmethod
    def _resolve_container_cache() -> Cache | None:
        try:
            container = get_container()
            if container.has(Cache):
                return container.resolve(Cache)
        except RuntimeError:
            pass
        return None

    @classmethod
    def get_instance(cls) -> RateLimiterManager:
        """
        Return the active ``RateLimiterManager`` singleton for the current container
        (or a standalone fallback instance when called outside a container).
        """
        try:
            container = get_container()
        except RuntimeError:
            if cls._instance is None:
                cls._instance = cls()
            return cls._instance

        if container.has(cls):
            return container.resolve(cls)

        inst = cls._container_instances.get(container)
        if inst is None:
            inst = cls()
            cls._container_instances[container] = inst
        return inst

    @classmethod
    def set_instance(cls, manager: RateLimiterManager | None) -> None:
        """Set or clear the standalone fallback ``RateLimiterManager`` (primarily for tests)."""
        cls._instance = manager

    @property
    def prefix(self) -> str:
        """Key namespace prefix applied before passing keys to the cache driver."""
        return self._prefix

    def _storage_key(self, key: str) -> str:
        valid_key = _validate_key(key)
        return f"{self._prefix}{valid_key}"

    def _timer_pair_keys(self, key: str) -> tuple[str, str]:
        """Return structurally disjoint counter and timer keys for non-native-TTL drivers."""
        valid_key = _validate_key(key)
        return f"{self._prefix}c:{valid_key}", f"{self._prefix}t:{valid_key}"

    def _configured_store_name(self) -> str | None:
        if self._store is not None:
            return self._store
        cfg = self._config
        if cfg is None:
            return None
        raw_limiter = cfg.get("cache.limiter", None)
        if raw_limiter is None:
            return None
        if not isinstance(raw_limiter, str):
            raise ConfigurationError(
                f"Invalid cache.limiter setting: expected str or None, got {type(raw_limiter).__name__}"
            )
        if "\x00" in raw_limiter or "\r" in raw_limiter or "\n" in raw_limiter:
            raise ConfigurationError(
                "Invalid cache.limiter setting: must not contain NUL, CR, or LF characters."
            )
        stripped = raw_limiter.strip()
        return stripped if stripped else None

    def resolve_driver(self) -> CacheDriver:
        """Resolve the configured cache driver for this rate limiter."""
        if self._driver is not None:
            return self._driver
        cache_mgr = self._cache
        if cache_mgr is None:
            cache_mgr = Cache(config=self._config)
            self._cache = cache_mgr
            self._owns_cache = True
        store_name = self._configured_store_name()
        return cache_mgr.driver(store_name)

    def _active_fake_target(self) -> RateLimiterManager | None:
        if self._driver is not None:
            return None
        fake = _fake_var.get()
        if fake is None:
            return None
        return fake.store(self._store)

    def store(self, name: str | None = None) -> RateLimiterManager:
        """Return a rate limiter manager bound to a specific named cache store."""
        validated = _validate_explicit_store_name(name)
        if self._fake_owner is not None:
            return self._fake_owner.store(validated)
        fake = _fake_var.get()
        if fake is not None and self._driver is None:
            return fake.store(validated)
        return RateLimiterManager(
            cache=self._cache,
            config=self._config,
            store=validated,
            prefix=self._prefix,
            clock=self._clock,
        )

    async def _sync_timer_window_locked(
        self,
        driver: CacheDriver,
        storage_key: str,
        timer_key: str,
    ) -> float | None:
        raw_timer = await driver.get(timer_key, _SENTINEL)
        if raw_timer is _SENTINEL:
            if await driver.has(storage_key):
                await driver.forget(storage_key)
            return None
        if isinstance(raw_timer, bool):
            await driver.forget(storage_key)
            await driver.forget(timer_key)
            return None
        try:
            expires_at = float(raw_timer)
        except (TypeError, ValueError):
            await driver.forget(storage_key)
            await driver.forget(timer_key)
            return None
        if not math.isfinite(expires_at) or self._clock() >= expires_at:
            await driver.forget(storage_key)
            await driver.forget(timer_key)
            return None
        return expires_at

    async def _increment_with_timer_locked(
        self,
        driver: CacheDriver,
        storage_key: str,
        timer_key: str,
        *,
        amount: int,
        decay_seconds: float,
        max_value: int | None = None,
    ) -> tuple[bool, int]:
        expires_at = await self._sync_timer_window_locked(
            driver, storage_key, timer_key
        )
        raw_count = await driver.get(storage_key, _SENTINEL)
        current = (
            0
            if raw_count is _SENTINEL
            else _coerce_counter_int(raw_count, action="increment")
        )
        effective_current = max(0, current)
        if max_value is not None and effective_current >= max_value:
            return False, effective_current

        new_count = effective_current + amount
        now = self._clock()
        if raw_count is _SENTINEL or expires_at is None:
            expires_at = now + decay_seconds
            await driver.set(timer_key, expires_at, ttl=decay_seconds)
            await driver.set(storage_key, new_count, ttl=decay_seconds)
        else:
            remaining = max(0.001, expires_at - now)
            await driver.set(storage_key, new_count, ttl=remaining)
        return True, new_count

    @overload
    async def attempt(
        self,
        key: str,
        max_attempts: int,
        callback: Callable[[], Awaitable[None]],
        decay_seconds: float = 60,
    ) -> bool: ...

    @overload
    async def attempt(
        self,
        key: str,
        max_attempts: int,
        callback: Callable[[], Awaitable[_R]],
        decay_seconds: float = 60,
    ) -> _R | bool: ...

    @overload
    async def attempt(
        self,
        key: str,
        max_attempts: int,
        callback: Callable[[], None],
        decay_seconds: float = 60,
    ) -> bool: ...

    @overload
    async def attempt(
        self,
        key: str,
        max_attempts: int,
        callback: Callable[[], _R],
        decay_seconds: float = 60,
    ) -> _R | bool: ...

    async def attempt(
        self,
        key: str,
        max_attempts: int,
        callback: Callable[[], Any],
        decay_seconds: float = 60,
    ) -> Any:
        """
        Attempt to execute ``callback`` if ``key`` has not reached ``max_attempts``
        within ``decay_seconds``.

        Keys are case-sensitive. The first caller initializing an empty window sets
        its ``decay_seconds`` expiration; subsequent callers in the same window preserve
        that expiration. Returns ``False`` when rate limited; otherwise executes
        ``callback`` (sync or async) and returns its result (or ``True`` if ``callback``
        returns ``None``). Exceptions and ``asyncio.CancelledError`` propagate without
        automatically refunding the consumed attempt.
        """
        fake_target = self._active_fake_target()
        if fake_target is not None:
            return await fake_target.attempt(
                key, max_attempts, callback, decay_seconds=decay_seconds
            )

        storage_key = self._storage_key(key)
        validated_max = _validate_max_attempts(max_attempts)
        validated_decay = _validate_decay_seconds(decay_seconds)
        if not callable(callback):
            raise TypeError(
                f"RateLimiter.attempt() callback must be callable, got {type(callback).__name__}"
            )

        driver = self.resolve_driver()
        if _driver_supports_native_ttl(driver):
            allowed, _ = await driver._atomic_increment_if_below(
                storage_key,
                validated_max,
                amount=1,
                ttl=validated_decay,
            )
            if not allowed:
                return False
            return await _invoke_callback(callback)

        counter_key, timer_key = self._timer_pair_keys(key)
        async with driver._acquire_key_lock(counter_key, raise_on_timeout=True):
            allowed, _ = await self._increment_with_timer_locked(
                driver,
                counter_key,
                timer_key,
                amount=1,
                decay_seconds=validated_decay,
                max_value=validated_max,
            )
            if not allowed:
                return False

        return await _invoke_callback(callback)

    async def too_many_attempts(self, key: str, max_attempts: int) -> bool:
        """Return ``True`` if ``key`` has reached or exceeded ``max_attempts``."""
        fake_target = self._active_fake_target()
        if fake_target is not None:
            return await fake_target.too_many_attempts(key, max_attempts)

        validated_max = _validate_max_attempts(max_attempts)
        return (await self.attempts(key)) >= validated_max

    async def increment(
        self,
        key: str,
        decay_seconds: float = 60,
        amount: int = 1,
    ) -> int:
        """
        Atomically increment the attempt counter for ``key`` by ``amount`` and return
        the updated count. Initializes the decay window to ``decay_seconds`` when new.
        """
        fake_target = self._active_fake_target()
        if fake_target is not None:
            return await fake_target.increment(
                key, decay_seconds=decay_seconds, amount=amount
            )

        storage_key = self._storage_key(key)
        validated_decay = _validate_decay_seconds(decay_seconds)
        validated_amount = _validate_amount(amount)

        driver = self.resolve_driver()
        if _driver_supports_native_ttl(driver):
            return await driver._atomic_increment_window(
                storage_key, amount=validated_amount, ttl=validated_decay
            )

        counter_key, timer_key = self._timer_pair_keys(key)
        async with driver._acquire_key_lock(counter_key, raise_on_timeout=True):
            _, new_count = await self._increment_with_timer_locked(
                driver,
                counter_key,
                timer_key,
                amount=validated_amount,
                decay_seconds=validated_decay,
            )
            return new_count

    async def hit(self, key: str, decay_seconds: float = 60) -> int:
        """Increment the attempt counter for ``key`` by ``1``."""
        return await self.increment(key, decay_seconds=decay_seconds, amount=1)

    async def decrement(
        self,
        key: str,
        decay_seconds: float = 60,
        amount: int = 1,
    ) -> int:
        """
        Atomically decrement the attempt counter for ``key`` by ``amount``, clamping at ``0``.
        """
        fake_target = self._active_fake_target()
        if fake_target is not None:
            return await fake_target.decrement(
                key, decay_seconds=decay_seconds, amount=amount
            )

        storage_key = self._storage_key(key)
        validated_decay = _validate_decay_seconds(decay_seconds)
        validated_amount = _validate_amount(amount)

        driver = self.resolve_driver()
        if _driver_supports_native_ttl(driver):
            return await driver._atomic_clamped_decrement(
                storage_key, amount=validated_amount
            )

        counter_key, timer_key = self._timer_pair_keys(key)
        async with driver._acquire_key_lock(counter_key, raise_on_timeout=True):
            expires_at = await self._sync_timer_window_locked(
                driver, counter_key, timer_key
            )
            raw_count = await driver.get(counter_key, _SENTINEL)
            if raw_count is _SENTINEL:
                return 0
            current = _coerce_counter_int(raw_count, action="decrement")
            if current <= validated_amount:
                await driver.forget(counter_key)
                await driver.forget(timer_key)
                return 0
            new_count = current - validated_amount
            remaining = (
                max(0.001, expires_at - self._clock())
                if expires_at is not None
                else validated_decay
            )
            await driver.set(counter_key, new_count, ttl=remaining)
            return new_count

    async def attempts(self, key: str) -> int:
        """Return the number of recorded attempts for ``key`` in the active window."""
        fake_target = self._active_fake_target()
        if fake_target is not None:
            return await fake_target.attempts(key)

        storage_key = self._storage_key(key)
        driver = self.resolve_driver()
        if _driver_supports_native_ttl(driver):
            return _parse_stored_count(await driver.get(storage_key, None))

        counter_key, timer_key = self._timer_pair_keys(key)
        async with driver._acquire_key_lock(counter_key, raise_on_timeout=True):
            await self._sync_timer_window_locked(driver, counter_key, timer_key)
            return _parse_stored_count(await driver.get(counter_key, None))

    async def remaining(self, key: str, max_attempts: int) -> int:
        """Return the number of attempts remaining for ``key`` (clamped at ``0``)."""
        fake_target = self._active_fake_target()
        if fake_target is not None:
            return await fake_target.remaining(key, max_attempts)

        validated_max = _validate_max_attempts(max_attempts)
        used = await self.attempts(key)
        return max(0, validated_max - used)

    async def retries_left(self, key: str, max_attempts: int) -> int:
        """Alias for :meth:`remaining`."""
        return await self.remaining(key, max_attempts)

    async def available_in(self, key: str) -> int:
        """
        Return the number of seconds remaining until the current window resets (``0`` if none).
        """
        fake_target = self._active_fake_target()
        if fake_target is not None:
            return await fake_target.available_in(key)

        storage_key = self._storage_key(key)
        driver = self.resolve_driver()
        if _driver_supports_native_ttl(driver):
            remaining = await driver.ttl(storage_key)
            if remaining is None or remaining <= 0.0:
                return 0
            return max(1, math.ceil(remaining))

        counter_key, timer_key = self._timer_pair_keys(key)
        async with driver._acquire_key_lock(counter_key, raise_on_timeout=True):
            expires_at = await self._sync_timer_window_locked(
                driver, counter_key, timer_key
            )
            if expires_at is None:
                return 0
            remaining = expires_at - self._clock()
            if remaining <= 0.0:
                return 0
            return max(1, math.ceil(remaining))

    async def clear(self, key: str) -> None:
        """Reset all recorded attempts and expiration state for ``key``."""
        await self.reset_attempts(key)

    async def reset_attempts(self, key: str) -> bool:
        """Clear recorded attempts for ``key``, returning True if an entry existed."""
        fake_target = self._active_fake_target()
        if fake_target is not None:
            return await fake_target.reset_attempts(key)

        storage_key = self._storage_key(key)
        driver = self.resolve_driver()
        if _driver_supports_native_ttl(driver):
            return await driver.forget(storage_key)

        counter_key, timer_key = self._timer_pair_keys(key)
        async with driver._acquire_key_lock(counter_key, raise_on_timeout=True):
            cleared_counter = await driver.forget(counter_key)
            cleared_timer = await driver.forget(timer_key)
            return cleared_counter or cleared_timer

    async def close(self) -> None:
        """Close the underlying Cache instance only if owned by this manager."""
        if self._owns_cache and self._cache is not None:
            await self._cache.close()
            self._cache = None
            self._owns_cache = False


class RateLimiterFake:
    """
    ContextVar-isolated in-memory test double for ``RateLimiter`` with deterministic
    controllable clock advancement (``fake.advance(seconds)``).
    """

    def __init__(
        self,
        *,
        default_store: str | None = None,
        prefix: str = RateLimiterManager.DEFAULT_PREFIX,
    ) -> None:
        self._now: float = 1_000_000.0
        self._default_store = _validate_explicit_store_name(default_store)
        self._prefix = _validate_prefix(prefix)
        self._drivers: dict[str | None, MemoryDriver] = {}
        self._managers: dict[str | None, RateLimiterManager] = {}
        self._token: Token[RateLimiterFake | None] | None = None

    def _clock(self) -> float:
        return self._now

    def __enter__(self) -> Self:
        return self

    def __exit__(
        self,
        exc_type: type[BaseException] | None,
        exc_val: BaseException | None,
        exc_tb: TracebackType | None,
    ) -> None:
        self._restore_token()

    async def __aenter__(self) -> Self:
        return self

    async def __aexit__(
        self,
        exc_type: type[BaseException] | None,
        exc_val: BaseException | None,
        exc_tb: TracebackType | None,
    ) -> None:
        self._restore_token()

    def _restore_token(self) -> None:
        token, self._token = self._token, None
        if token is None:
            RateLimiter.restore()
            return
        try:
            _fake_var.reset(token)
        except ValueError:
            RateLimiter.restore()

    def store(self, name: str | None = None) -> RateLimiterManager:
        """Return a fake-backed ``RateLimiterManager`` isolated to store ``name``."""
        validated = _validate_explicit_store_name(name)
        bucket: str | None = (
            validated if validated is not None else self._default_store
        )
        manager = self._managers.get(bucket)
        if manager is not None:
            return manager

        driver = self._drivers.get(bucket)
        if driver is None:
            bucket_label = bucket if bucket is not None else "__default__"
            driver = MemoryDriver(
                prefix=f"fake_rate_limiter:{bucket_label}:",
                clock=self._clock,
                max_items=None,
            )
            self._drivers[bucket] = driver

        manager = RateLimiterManager(
            driver=driver,
            prefix=self._prefix,
            clock=self._clock,
            _fake_owner=self,
        )
        self._managers[bucket] = manager
        return manager

    def advance(self, seconds: float) -> Self:
        """Advance the fake rate-limiter clock by ``seconds`` without sleeping."""
        if isinstance(seconds, bool) or not isinstance(seconds, (int, float)):
            raise TypeError(
                f"advance() seconds must be int or float, got {type(seconds).__name__}"
            )
        delta = float(seconds)
        if not math.isfinite(delta) or delta < 0.0:
            raise ValueError(
                f"advance() seconds must be finite and >= 0, got {seconds!r}"
            )
        self._now += delta
        return self

    def travel(self, seconds: float) -> Self:
        """Alias for :meth:`advance`."""
        return self.advance(seconds)

    def reset(self) -> None:
        """Clear all recorded attempts across every faked store."""
        for driver in self._drivers.values():
            driver._clear_all_sync()

    @overload
    async def attempt(
        self,
        key: str,
        max_attempts: int,
        callback: Callable[[], Awaitable[None]],
        decay_seconds: float = 60,
    ) -> bool: ...

    @overload
    async def attempt(
        self,
        key: str,
        max_attempts: int,
        callback: Callable[[], Awaitable[_R]],
        decay_seconds: float = 60,
    ) -> _R | bool: ...

    @overload
    async def attempt(
        self,
        key: str,
        max_attempts: int,
        callback: Callable[[], None],
        decay_seconds: float = 60,
    ) -> bool: ...

    @overload
    async def attempt(
        self,
        key: str,
        max_attempts: int,
        callback: Callable[[], _R],
        decay_seconds: float = 60,
    ) -> _R | bool: ...

    async def attempt(
        self,
        key: str,
        max_attempts: int,
        callback: Callable[[], Any],
        decay_seconds: float = 60,
    ) -> Any:
        return await self.store().attempt(
            key, max_attempts, callback, decay_seconds=decay_seconds
        )

    async def too_many_attempts(self, key: str, max_attempts: int) -> bool:
        return await self.store().too_many_attempts(key, max_attempts)

    async def increment(
        self,
        key: str,
        decay_seconds: float = 60,
        amount: int = 1,
    ) -> int:
        return await self.store().increment(
            key, decay_seconds=decay_seconds, amount=amount
        )

    async def hit(self, key: str, decay_seconds: float = 60) -> int:
        return await self.store().hit(key, decay_seconds=decay_seconds)

    async def decrement(
        self,
        key: str,
        decay_seconds: float = 60,
        amount: int = 1,
    ) -> int:
        return await self.store().decrement(
            key, decay_seconds=decay_seconds, amount=amount
        )

    async def attempts(self, key: str) -> int:
        return await self.store().attempts(key)

    async def remaining(self, key: str, max_attempts: int) -> int:
        return await self.store().remaining(key, max_attempts)

    async def retries_left(self, key: str, max_attempts: int) -> int:
        return await self.store().retries_left(key, max_attempts)

    async def available_in(self, key: str) -> int:
        return await self.store().available_in(key)

    async def clear(self, key: str) -> None:
        await self.store().clear(key)

    async def reset_attempts(self, key: str) -> bool:
        return await self.store().reset_attempts(key)


class RateLimiter:
    """
    Static-style asynchronous facade for SwiftPY's cache-backed rate limiter.

    Backed by the container-scoped ``RateLimiterManager`` singleton (or the
    task-local ``RateLimiterFake`` when ``RateLimiter.fake()`` is active).
    """

    @classmethod
    def _manager(cls) -> RateLimiterManager:
        return RateLimiterManager.get_instance()

    @classmethod
    def _resolve_fake_defaults(
        cls,
        store: str | None,
        prefix: str | None,
    ) -> tuple[str | None, str]:
        resolved_store = store
        resolved_prefix = prefix
        active_cfg = RateLimiterManager._resolve_active_config()
        active_manager: RateLimiterManager | None = None
        active_cache: Cache | None = None
        try:
            container = get_container()
            active_manager = container.get_singleton(RateLimiterManager)
            active_cache = container.get_singleton(Cache)
        except RuntimeError:
            active_manager = RateLimiterManager._instance

        if resolved_store is None:
            if active_manager is not None:
                try:
                    resolved_store = active_manager._configured_store_name()
                except ConfigurationError:
                    resolved_store = None
            elif active_cfg is not None:
                raw_limiter = active_cfg.get("cache.limiter", None)
                if isinstance(raw_limiter, str) and raw_limiter.strip():
                    resolved_store = raw_limiter.strip()

            if resolved_store is None:
                if active_cache is not None:
                    resolved_store = active_cache.default_driver_name
                elif active_cfg is not None:
                    raw_default = active_cfg.get("cache.default", "redis")
                    if isinstance(raw_default, str) and raw_default.strip():
                        resolved_store = raw_default.strip()
                if resolved_store is None:
                    resolved_store = "redis"

        if resolved_prefix is None:
            if active_manager is not None:
                resolved_prefix = active_manager.prefix
            elif active_cfg is not None:
                raw_prefix = active_cfg.get(
                    "cache.limiter_prefix", RateLimiterManager.DEFAULT_PREFIX
                )
                resolved_prefix = (
                    raw_prefix
                    if isinstance(raw_prefix, str)
                    else RateLimiterManager.DEFAULT_PREFIX
                )
            else:
                resolved_prefix = RateLimiterManager.DEFAULT_PREFIX

        return resolved_store, resolved_prefix

    @classmethod
    def fake(
        cls,
        *,
        store: str | None = None,
        prefix: str | None = None,
    ) -> RateLimiterFake:
        """Activate a task-local ``RateLimiterFake`` in the current ``ContextVar``."""
        resolved_store, resolved_prefix = cls._resolve_fake_defaults(store, prefix)
        fake_instance = RateLimiterFake(
            default_store=resolved_store, prefix=resolved_prefix
        )
        fake_instance._token = _fake_var.set(fake_instance)
        return fake_instance

    @classmethod
    def restore(cls) -> None:
        """Disable ``RateLimiter.fake()`` in the active ``ContextVar``."""
        _fake_var.set(None)

    @classmethod
    def is_faked(cls) -> bool:
        """Return True if ``RateLimiter.fake()`` is active in the current ``ContextVar``."""
        return _fake_var.get() is not None

    @classmethod
    def store(cls, name: str | None = None) -> RateLimiterManager:
        """Resolve a rate limiter instance backed by a specific cache store."""
        fake = _fake_var.get()
        if fake is not None:
            return fake.store(name)
        return cls._manager().store(name)

    @overload
    @classmethod
    async def attempt(
        cls,
        key: str,
        max_attempts: int,
        callback: Callable[[], Awaitable[None]],
        decay_seconds: float = 60,
    ) -> bool: ...

    @overload
    @classmethod
    async def attempt(
        cls,
        key: str,
        max_attempts: int,
        callback: Callable[[], Awaitable[_R]],
        decay_seconds: float = 60,
    ) -> _R | bool: ...

    @overload
    @classmethod
    async def attempt(
        cls,
        key: str,
        max_attempts: int,
        callback: Callable[[], None],
        decay_seconds: float = 60,
    ) -> bool: ...

    @overload
    @classmethod
    async def attempt(
        cls,
        key: str,
        max_attempts: int,
        callback: Callable[[], _R],
        decay_seconds: float = 60,
    ) -> _R | bool: ...

    @classmethod
    async def attempt(
        cls,
        key: str,
        max_attempts: int,
        callback: Callable[[], Any],
        decay_seconds: float = 60,
    ) -> Any:
        """
        Attempt to execute ``callback`` if ``key`` has fewer than ``max_attempts``
        within ``decay_seconds``.
        """
        fake = _fake_var.get()
        if fake is not None:
            return await fake.attempt(
                key, max_attempts, callback, decay_seconds=decay_seconds
            )
        return await cls._manager().attempt(
            key, max_attempts, callback, decay_seconds=decay_seconds
        )

    @classmethod
    async def too_many_attempts(cls, key: str, max_attempts: int) -> bool:
        """Determine whether ``key`` has reached ``max_attempts``."""
        fake = _fake_var.get()
        if fake is not None:
            return await fake.too_many_attempts(key, max_attempts)
        return await cls._manager().too_many_attempts(key, max_attempts)

    @classmethod
    async def increment(
        cls,
        key: str,
        decay_seconds: float = 60,
        amount: int = 1,
    ) -> int:
        """Atomically increment attempts for ``key`` by ``amount``."""
        fake = _fake_var.get()
        if fake is not None:
            return await fake.increment(
                key, decay_seconds=decay_seconds, amount=amount
            )
        return await cls._manager().increment(
            key, decay_seconds=decay_seconds, amount=amount
        )

    @classmethod
    async def hit(cls, key: str, decay_seconds: float = 60) -> int:
        """Atomically increment attempts for ``key`` by ``1``."""
        return await cls.increment(key, decay_seconds=decay_seconds, amount=1)

    @classmethod
    async def decrement(
        cls,
        key: str,
        decay_seconds: float = 60,
        amount: int = 1,
    ) -> int:
        """Atomically decrement attempts for ``key`` by ``amount`` (clamped at ``0``)."""
        fake = _fake_var.get()
        if fake is not None:
            return await fake.decrement(
                key, decay_seconds=decay_seconds, amount=amount
            )
        return await cls._manager().decrement(
            key, decay_seconds=decay_seconds, amount=amount
        )

    @classmethod
    async def attempts(cls, key: str) -> int:
        """Return total attempts recorded for ``key`` in the current window."""
        fake = _fake_var.get()
        if fake is not None:
            return await fake.attempts(key)
        return await cls._manager().attempts(key)

    @classmethod
    async def remaining(cls, key: str, max_attempts: int) -> int:
        """Return remaining attempts allowed for ``key``."""
        fake = _fake_var.get()
        if fake is not None:
            return await fake.remaining(key, max_attempts)
        return await cls._manager().remaining(key, max_attempts)

    @classmethod
    async def retries_left(cls, key: str, max_attempts: int) -> int:
        """Alias for :meth:`remaining`."""
        return await cls.remaining(key, max_attempts)

    @classmethod
    async def available_in(cls, key: str) -> int:
        """Return seconds remaining until ``key`` resets (``0`` if available)."""
        fake = _fake_var.get()
        if fake is not None:
            return await fake.available_in(key)
        return await cls._manager().available_in(key)

    @classmethod
    async def clear(cls, key: str) -> None:
        """Clear attempts and expiration window for ``key``."""
        fake = _fake_var.get()
        if fake is not None:
            await fake.clear(key)
            return
        await cls._manager().clear(key)

    @classmethod
    async def reset_attempts(cls, key: str) -> bool:
        """Clear attempts for ``key``, returning True if an entry existed."""
        fake = _fake_var.get()
        if fake is not None:
            return await fake.reset_attempts(key)
        return await cls._manager().reset_attempts(key)

    @classmethod
    async def close(cls) -> None:
        """Close the active ``RateLimiterManager`` if it owns a standalone ``Cache``."""
        await cls._manager().close()


def _validate_limit_key(key: object) -> str:
    if isinstance(key, str):
        return key
    if isinstance(key, int) and not isinstance(key, bool):
        return str(key)
    raise TypeError(
        f"Limit key must be a str or int, got {type(key).__name__}"
    )


def _validate_limit_multiplier(value: object, *, unit: str) -> float:
    if isinstance(value, bool) or not isinstance(value, (int, float)):
        raise TypeError(
            f"{unit} must be int or float, got {type(value).__name__}"
        )
    numeric = float(value)
    if not math.isfinite(numeric) or numeric <= 0.0:
        raise ValueError(
            f"{unit} must be a finite positive number, got {value!r}"
        )
    return numeric


class Limit:
    """
    Declarative rate-limit configuration descriptor for exception throttling and
    cache-backed rate limiting.
    """

    __slots__ = ("_decay_seconds", "_key", "_max_attempts")

    def __init__(
        self,
        key: str = "",
        max_attempts: int = 60,
        decay_seconds: float = 60,
    ) -> None:
        self._key: str = _validate_limit_key(key)
        self._max_attempts: int = _validate_max_attempts(max_attempts)
        self._decay_seconds: float = _validate_decay_seconds(decay_seconds)

    @property
    def key(self) -> str:
        """Configured rate-limit bucket key (empty string means use default key)."""
        return self._key

    @property
    def max_attempts(self) -> int:
        """Maximum allowed attempts within the configured decay window."""
        return self._max_attempts

    @property
    def decay_seconds(self) -> float:
        """Window decay duration in seconds."""
        return self._decay_seconds

    @property
    def is_unlimited(self) -> bool:
        """Return ``True`` if this descriptor represents an unlimited quota."""
        return False

    def by(self, key: str | int) -> Self:
        """Set a custom partition key for this rate limit and return ``self``."""
        self._key = _validate_limit_key(key)
        return self

    @classmethod
    def per_second(cls, max_attempts: int, decay_seconds: float = 1) -> Limit:
        """Create a limit allowing ``max_attempts`` every ``decay_seconds`` second(s)."""
        return Limit(max_attempts=max_attempts, decay_seconds=decay_seconds)

    @classmethod
    def per_minute(cls, max_attempts: int, decay_minutes: float = 1) -> Limit:
        """Create a limit allowing ``max_attempts`` every ``decay_minutes`` minute(s)."""
        minutes = _validate_limit_multiplier(decay_minutes, unit="decay_minutes")
        return Limit(max_attempts=max_attempts, decay_seconds=minutes * 60.0)

    @classmethod
    def per_minutes(cls, decay_minutes: float, max_attempts: int) -> Limit:
        """Create a limit allowing ``max_attempts`` every ``decay_minutes`` minutes."""
        minutes = _validate_limit_multiplier(decay_minutes, unit="decay_minutes")
        return Limit(max_attempts=max_attempts, decay_seconds=minutes * 60.0)

    @classmethod
    def per_hour(cls, max_attempts: int, decay_hours: float = 1) -> Limit:
        """Create a limit allowing ``max_attempts`` every ``decay_hours`` hour(s)."""
        hours = _validate_limit_multiplier(decay_hours, unit="decay_hours")
        return Limit(max_attempts=max_attempts, decay_seconds=hours * 3600.0)

    @classmethod
    def per_hours(cls, decay_hours: float, max_attempts: int) -> Limit:
        """Create a limit allowing ``max_attempts`` every ``decay_hours`` hours."""
        hours = _validate_limit_multiplier(decay_hours, unit="decay_hours")
        return Limit(max_attempts=max_attempts, decay_seconds=hours * 3600.0)

    @classmethod
    def per_day(cls, max_attempts: int, decay_days: float = 1) -> Limit:
        """Create a limit allowing ``max_attempts`` every ``decay_days`` day(s)."""
        days = _validate_limit_multiplier(decay_days, unit="decay_days")
        return Limit(max_attempts=max_attempts, decay_seconds=days * 86400.0)

    @classmethod
    def per_days(cls, decay_days: float, max_attempts: int) -> Limit:
        """Create a limit allowing ``max_attempts`` every ``decay_days`` days."""
        days = _validate_limit_multiplier(decay_days, unit="decay_days")
        return Limit(max_attempts=max_attempts, decay_seconds=days * 86400.0)

    @classmethod
    def none(cls) -> Unlimited:
        """Create an unlimited rate-limit descriptor (no throttling)."""
        return Unlimited()

    def __eq__(self, other: object) -> bool:
        if type(self) is not type(other):
            return False
        assert isinstance(other, Limit)
        return (
            self._key == other._key
            and self._max_attempts == other._max_attempts
            and self._decay_seconds == other._decay_seconds
        )

    def __repr__(self) -> str:
        return (
            f"Limit(key={self._key!r}, max_attempts={self._max_attempts!r}, "
            f"decay_seconds={self._decay_seconds!r})"
        )


class Unlimited(Limit):
    """Rate-limit descriptor representing no limit."""

    __slots__ = ()

    def __init__(self, key: str = "") -> None:
        super().__init__(
            key=key,
            max_attempts=_MAX_SAFE_COUNTER,
            decay_seconds=60.0,
        )

    @property
    def is_unlimited(self) -> bool:
        """Return ``True`` for unlimited descriptors."""
        return True

    def __repr__(self) -> str:
        return f"Unlimited(key={self._key!r})"


__all__ = [
    "Limit",
    "RateLimiter",
    "RateLimiterFake",
    "RateLimiterManager",
    "Unlimited",
]
