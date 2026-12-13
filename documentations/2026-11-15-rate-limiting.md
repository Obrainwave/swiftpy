# Rate Limiting (`RateLimiter`, `RateLimiterManager`, `RateLimiterFake`)

## Introduction

SwiftPY includes an asynchronous, cache-backed fixed-window rate limiting abstraction through **`RateLimiter`**, **`RateLimiterManager`**, and the **`rate_limiter()`** helper. Paired with your configured cache store (`RedisDriver`, `MemoryDriver`, or a custom `CacheDriver`), it lets you limit any sensitive or expensive application action—such as sending emails/messages, triggering webhooks, generating exports, or calling external APIs—within a specified window of seconds.

> [!NOTE]
> Looking for brute-force login lockout protection or LLM pipeline throttling?
> - Authentication attempts (`Auth.attempt()`) include built-in **`LoginThrottle`** protection (`config/auth.py`). See [Authentication & Security](2026-11-15-authentication-and-security.md).
> - Outbound LLM pipelines include **`AIRateLimitMiddleware`**. See [AI Subsystem](2026-11-15-ai-subsystem.md).
> - **`RateLimiter`** is the general-purpose, key-based rate limiter for application actions across your codebase.

```python
from swiftpy import (
    RateLimiter,
    RateLimiterFake,
    RateLimiterManager,
    TooManyRequestsError,
    rate_limiter,
)
```

---

## Configuration & Cache Store Selection

By default, `RateLimiter` uses your application's default cache store (`cache.default` in `config/cache.py`, defaulting to `"redis"`). To isolate rate-limit counters on a dedicated cache store (for instance, keeping rate-limit keys in Redis even when general caching uses `"memory"`), set `"limiter"` in `config/cache.py` or `CACHE_LIMITER` in `.env`:

```python
# config/cache.py
from swiftpy.helpers.helper import env

CONFIG: dict[str, object] = {
    "default": env("CACHE_DRIVER", "redis"),
    "limiter": env("CACHE_LIMITER") or None,
    "prefix": env("CACHE_PREFIX", "swiftpy_cache:"),
    "default_ttl": int(env("CACHE_DEFAULT_TTL", "3600") or "3600"),
    "stores": {
        "redis": {
            "driver": "redis",
            "host": env("REDIS_HOST", "127.0.0.1"),
            "port": int(env("REDIS_PORT", "6379") or "6379"),
            "password": env("REDIS_PASSWORD", None),
            "database": int(env("REDIS_CACHE_DB", "0") or "0"),
            "prefix": env("CACHE_PREFIX", "swiftpy_cache:"),
            "ttl": int(env("CACHE_DEFAULT_TTL", "3600") or "3600"),
        },
        "memory": {
            "driver": "memory",
            "prefix": env("CACHE_PREFIX", "swiftpy_cache:"),
            "ttl": int(env("CACHE_DEFAULT_TTL", "3600") or "3600"),
        },
    },
}
```

```env
CACHE_DRIVER=memory
CACHE_LIMITER=redis
```

- **Key isolation & case sensitivity:** `RateLimiter` namespaces keys under `"rate_limiter:"` by default (configurable via `cache.limiter_prefix`), so `RateLimiter.attempt("send-message:1", ...)` will never overwrite or collide with `await cache().set("send-message:1", ...)`. Keys are case-sensitive (`"User:1"` and `"user:1"` track separate limits).
- **Window & failure semantics:** The first request that opens a new window determines its `decay_seconds` expiration (subsequent requests in that window preserve the remaining TTL). Both ordinary exceptions and `asyncio.CancelledError` raised by an `attempt()` callback keep the attempt consumed and propagate directly; call `await RateLimiter.decrement(key)` explicitly if your workflow refunds transient errors.
- **Inspecting active drivers:** Run `swiftpy about` to verify the resolved **Rate Limiter** driver under `Drivers`. When `auth.throttle.store` is unset, `LoginThrottle` also falls back to `cache.limiter` before `cache.default`.
- **Selecting a store per call:** Use `RateLimiter.store("redis")` or `rate_limiter("redis")` to target a named store explicitly for a single operation.

---

## Basic Usage (`RateLimiter.attempt`)

The simplest way to rate limit an action is `await RateLimiter.attempt(key, max_attempts, callback, decay_seconds=60)`. It supports both `async def` and synchronous callbacks:

- When the key has reached `max_attempts`, `attempt()` returns `False` **without** invoking `callback`.
- When allowed, it atomically reserves an attempt and executes `callback`, returning the callback's return value—or `True` if `callback` returns `None`.

```python
from swiftpy import CurrentUser, Request, Response, TooManyRequestsError, json_response
from swiftpy.cache import RateLimiter


@app.post("/messages")
async def send_message(request: Request, user: CurrentUser) -> Response:
    key = f"send-message:{user.id}"

    async def deliver() -> dict[str, str]:
        # Send message...
        return {"status": "sent"}

    executed = await RateLimiter.attempt(
        key,
        max_attempts=5,
        callback=deliver,
    )

    if executed is False:
        retry_after = await RateLimiter.available_in(key)
        raise TooManyRequestsError("Too many messages sent!", retry_after=retry_after)

    return json_response(executed)
```

> [!TIP]
> - Check `if executed is False:` when your callback may return a falsy value such as `0`, `""`, or `[]`. When `callback` returns `None`, `attempt()` returns `True` so `if not executed:` works cleanly.
> - Because `False` signals that a request was rate limited, avoid callbacks that intentionally return `False` (use manual `increment()` / `too_many_attempts()` checks instead when a boolean return value is meaningful).
> - Under strict static type checkers (`mypy` / `pyrefly`), non-void callbacks return `_R | bool` (to stay sound for `T | None` callbacks where `None` becomes `True`); narrow non-bool payloads with `if isinstance(executed, bool):` before indexing or passing them to strictly typed consumers.

### Custom Decay Window (`decay_seconds`)

Pass `decay_seconds` as the fourth argument (or keyword argument) to customize how long the window lasts before attempts reset—for example, five attempts every two minutes (`120` seconds):

```python
executed = await RateLimiter.attempt(
    f"send-message:{user.id}",
    5,
    lambda: {"queued": True},
    decay_seconds=120,
)
```

---

## Manually Inspecting & Incrementing Attempts

When you need finer control—such as incrementing counters only on specific outcomes, reading remaining quota, or computing HTTP `Retry-After` headers—use the manual methods directly.

### Checking `too_many_attempts` and `increment`

```python
key = f"send-message:{user.id}"

if await RateLimiter.too_many_attempts(key, max_attempts=5):
    return json_response({"detail": "Too many attempts!"}, status_code=429)

await RateLimiter.increment(key)
# Send message...
```

### Atomic Concurrent Rate Limiting (`increment` return value)

When an endpoint receives concurrent bursts, avoid separate `too_many_attempts()` + `increment()` checks. `await RateLimiter.increment()` executes atomically (via Lua script on Redis and `asyncio.Lock` on `MemoryDriver`), guaranteeing each concurrent request gets a unique monotonic count:

```python
key = f"send-message:{user.id}"
per_minute = 5

if await RateLimiter.increment(key) > per_minute:
    retry_after = await RateLimiter.available_in(key)
    raise TooManyRequestsError("Too many attempts!", retry_after=retry_after)

# Send message...
```

### Custom Increment Weights, `remaining`, and `decrement`

- **Increment by more than 1:** Pass `amount` to weight expensive operations (for example, batch imports):

  ```python
  await RateLimiter.increment(f"bulk-export:{user.id}", amount=5)
  ```

- **Inspect quota:** `await RateLimiter.remaining(key, max_attempts)` returns how many attempts remain in the current window (`0` when exhausted), and `await RateLimiter.attempts(key)` returns the current count:

  ```python
  key = f"send-message:{user.id}"

  if await RateLimiter.remaining(key, max_attempts=5):
      await RateLimiter.increment(key)
      # Send message...
  ```

- **Decrement / refund attempts:** `await RateLimiter.decrement(key, amount=1)` atomically reduces the count (clamped at `0`, preserving the active window TTL and deleting the entry if it reaches `0`). Note that `RateLimiter.attempt()` keeps an attempt counted if `callback` raises an exception—call `await RateLimiter.decrement(key)` in an `except` block if you want to refund transient failures.

---

## Determining Limiter Availability (`available_in`)

When a key has exhausted its attempts, `await RateLimiter.available_in(key)` returns the integer number of seconds remaining (rounded up) until the window resets, or `0` if attempts are currently available:

```python
key = f"send-message:{user.id}"

if await RateLimiter.too_many_attempts(key, max_attempts=5):
    seconds = await RateLimiter.available_in(key)
    return json_response(
        {"detail": f"You may try again in {seconds} seconds."},
        status_code=429,
        headers={"Retry-After": str(seconds)},
    )

await RateLimiter.increment(key)
# Send message...
```

Under the hood, `available_in()` queries the resolved driver's native `ttl()` on the namespaced limiter key (`PTTL` on Redis, controllable monotonic clock on `MemoryDriver`), eliminating wall-clock skew across multiple application workers, and falls back to structurally disjoint counter/timer keys on custom drivers without native TTL inspection.

---

## Clearing Attempts (`clear` / `reset_attempts`)

Reset all recorded attempts and the active window for a key with `await RateLimiter.clear(key)` (or `await RateLimiter.reset_attempts(key)` to check whether an entry existed):

```python
async def mark_message_read(message: Message) -> Message:
    await message.mark_as_read()
    await RateLimiter.clear(f"send-message:{message.user_id}")
    return message
```

---

## Dependency Injection & `rate_limiter()` Helper

Instead of calling the static `RateLimiter` facade, you can inject `RateLimiterManager` directly into route handlers or services, or resolve it with `rate_limiter()`:

```python
from swiftpy import RateLimiterManager, rate_limiter


@app.post("/exports")
async def create_export(limiter: RateLimiterManager) -> dict[str, object]:
    executed = await limiter.attempt("exports:daily", 3, lambda: {"started": True}, decay_seconds=86400)
    return {"executed": executed}


# Or via the helper function:
async def check_quota(user_id: int) -> int:
    return await rate_limiter("redis").remaining(f"send-message:{user_id}", 5)
```

---

## Testing with `RateLimiter.fake()`

Use `RateLimiter.fake()` in tests to isolate counters per `asyncio.Task` (`ContextVar`) and fast-forward decay windows deterministically without `asyncio.sleep()`:

```python
from swiftpy import RateLimiter


async def test_rate_limit_resets_after_decay() -> None:
    with RateLimiter.fake() as fake:
        assert await RateLimiter.attempt("send:1", 1, lambda: "ok", decay_seconds=60) == "ok"
        assert await RateLimiter.attempt("send:1", 1, lambda: "ok", decay_seconds=60) is False
        assert await RateLimiter.available_in("send:1") == 60

        fake.advance(60)
        assert await RateLimiter.available_in("send:1") == 0
        assert await RateLimiter.attempt("send:1", 1, lambda: "ok", decay_seconds=60) == "ok"
```

---

## Declarative Limit Descriptors (`Limit` & `Unlimited`)

Use `Limit` to express declarative quota windows (used directly by `exceptions.throttle(...)` and custom rate-limiting policies):

```python
from swiftpy import Limit, Unlimited

Limit.per_second(5)                  # 5 attempts per 1 second
Limit.per_minute(60)                 # 60 attempts per 60 seconds
Limit.per_minutes(5, 100)            # 100 attempts every 5 minutes
Limit.per_hour(1000)                 # 1,000 attempts per hour
Limit.per_hours(2, 500)              # 500 attempts every 2 hours
Limit.per_day(5000)                  # 5,000 attempts per day
Limit.per_days(7, 10000)             # 10,000 attempts every 7 days
Limit.none()                         # Returns Unlimited() (bypasses throttling)

# Partition the quota bucket by tenant, provider, or user ID:
per_tenant = Limit.per_minute(100).by(f"tenant:{tenant_id}")
```

`Limit` exposes read-only `key`, `max_attempts`, `decay_seconds`, and `is_unlimited` properties, and validates partition keys and positive finite durations upfront.

---

## Important Defaults & Production Safeguards

- **Use Redis (`CACHE_LIMITER=redis`) in multi-worker production deployments:** `MemoryDriver` is process-local and applies LRU eviction (`max_items=1000`), which is ideal for tests and single-worker local dev but will not enforce shared limits across Gunicorn/Uvicorn workers. `Application.startup()` logs a warning if `APP_ENV=production` resolves the rate limiter to `"memory"`.
- **Backend failures fail loud:** If Redis is unreachable or returns an operational error (`READONLY`, `OOM`, `NOPERM`, etc.), `RateLimiter` propagates `RedisError` rather than silently weakening distributed limits per worker.
- **Validate keys and durations:** Empty/whitespace keys, control characters (`\r`, `\n`, `\x00`), negative or out-of-range `max_attempts` / `amount`, and non-positive, non-finite, or out-of-range `decay_seconds` raise explicit `TypeError` / `ValueError`.
- **Non-blocking async execution:** Every `RateLimiter` operation is `async def` and uses the container's shared `Cache` connection pool cleanly on startup and shutdown.

---

## Next Step

Continue to [Filesystem Storage, Uploads & Mail](2026-11-15-filesystem-storage-and-mail.md) or review [Cache, Events & Background Queues](2026-11-15-cache-events-and-queues.md) for lower-level `Cache`, `EventDispatcher`, and `QueueWorker` configuration.
