# Outbound HTTP Client

SwiftPY provides an asynchronous, connection-pooled outbound HTTP client built on top of `httpx.AsyncClient` and exposed through the `Http` facade (`swiftpy` or `swiftpy.http.client`). It gives your application an expressive fluent API for REST calls, URI templates, multipart uploads, automatic retries, request/response middleware, concurrent request pools and batches, post-response deferred batches, reusable macros, and `ContextVar`-isolated testing fakes.

> [!NOTE]
> **Inbound vs. Outbound HTTP Types:** SwiftPY uses `Request` and `Response` (`swiftpy.http.request` / `swiftpy.http.response`) for incoming ASGI requests/responses, and `HttpRequest` / `HttpResponse` (`swiftpy.http.client`) for outgoing HTTP client calls. Both can be imported side-by-side without shadowing.

```python
from swiftpy import (
    BatchInProgressException,
    ConnectionException,
    Http,
    HttpBatch,
    HttpFake,
    HttpPool,
    HttpRequest,
    HttpResponse,
    PendingRequest,
    RequestException,
)
```

---

## Configuration & Application Lifecycle

Outbound client defaults live under the `"client"` section of `config/http.py` and can be customized via `.env`:

| Env Variable | Config Key | Default | Description |
|---|---|---|---|
| `HTTP_CLIENT_TIMEOUT` | `http.client.timeout` | `30.0` | Total request timeout in seconds |
| `HTTP_CLIENT_CONNECT_TIMEOUT` | `http.client.connect_timeout` | `10.0` | TCP connection timeout in seconds |
| `HTTP_CLIENT_MAX_CONNECTIONS` | `http.client.max_connections` | `100` | Maximum pooled connections |
| `HTTP_CLIENT_MAX_KEEPALIVE_CONNECTIONS` | `http.client.max_keepalive_connections` | `20` | Maximum idle keep-alive connections |
| `HTTP_CLIENT_KEEPALIVE_EXPIRY` | `http.client.keepalive_expiry` | `30.0` | Keep-alive expiry in seconds |
| `HTTP_CLIENT_FOLLOW_REDIRECTS` | `http.client.follow_redirects` | `True` | Automatically follow `3xx` redirects |
| `HTTP_CLIENT_MAX_REDIRECTS` | `http.client.max_redirects` | `20` | Maximum redirects per request |
| `HTTP_CLIENT_VERIFY` | `http.client.verify` | `True` | TLS certificate verification (`True`/`False` or custom CA bundle file path) |
| `HTTP_CLIENT_TRUNCATE_EXCEPTIONS_AT` | `http.client.truncate_exceptions_at` | `120` | Default `RequestException` body truncation length (or `none` to disable) |

Each `Application` manages its own container-scoped `HttpClientManager` singleton. The underlying `httpx.AsyncClient` connection pool is created lazily on the first outbound call and closed cleanly during `Application.shutdown()`.

---

## Making Basic Requests & Inspecting Responses

Use `head`, `get`, `post`, `put`, `patch`, `delete`, or `send` on `Http`:

```python
response = await Http.get("https://api.example.com/users/1")
```

### Response Inspection & Status Predicates

Every call returns an `HttpResponse` supporting body inspection, dot-notation JSON lookups, direct JSON indexing, and semantic status predicates:

```python
text = response.body()                   # str
raw = response.content()                 # bytes
user_name = response.json("user.name")   # dot-notation lookup via Arr.get()
obj = response.object()                  # SimpleNamespace attribute access (obj.user.name)
items = response.collect("data.items")   # normalized list[Any]
stream = response.resource()             # fresh seekable io.BytesIO stream

# Direct JSON subscripting & membership checks
first_name = response["name"]
has_email = "email" in response

# Status & headers
code = response.status()                 # int (e.g. 200)
ctype = response.header("Content-Type")  # case-insensitive str ("" if missing)
cookies = response.headers().getlist("Set-Cookie")

# Outcome checks
response.successful()                    # 200 <= status < 300
response.redirect()                      # 300 <= status < 400
response.failed()                        # status >= 400
response.client_error()                  # 400 <= status < 500
response.server_error()                  # status >= 500

# Specific status code predicates
response.ok()                            # 200
response.created()                       # 201
response.accepted()                      # 202
response.no_content()                    # 204
response.moved_permanently()             # 301
response.found()                         # 302
response.bad_request()                   # 400
response.unauthorized()                  # 401
response.payment_required()              # 402
response.forbidden()                     # 403
response.not_found()                     # 404
response.request_timeout()               # 408
response.conflict()                      # 409
response.unprocessable_entity()          # 422
response.too_many_requests()             # 429
```

> [!NOTE]
> `response.json()` returns `None` (or your `default` when a `key` is supplied) for empty bodies, and raises `json.JSONDecodeError` on malformed non-empty payloads (such as an upstream HTML 502 page).

---

## Payloads, Query Parameters, URI Templates & Multipart Uploads

### JSON, Query Strings & Form Requests

`post`, `put`, `patch`, and `delete` encode dictionaries/lists as `application/json` by default:

```python
created = await Http.post(
    "https://api.example.com/users",
    {"name": "Steve", "role": "Network Administrator"},
)
```

For `GET` / `HEAD` query strings, pass a dictionary as the second argument or chain `with_query_parameters()`:

```python
page1 = await Http.get("https://api.example.com/users", {"name": "Taylor", "page": 1})

filtered = (
    await Http.retry(3, 100)
    .with_query_parameters({"name": "Taylor", "page": 1})
    .get("https://api.example.com/users")
)
```

Use `as_form()` for `application/x-www-form-urlencoded` submissions or `with_body()` for raw bytes/text payloads:

```python
await Http.as_form().post(
    "https://api.example.com/users",
    {"name": "Sara", "role": "Privacy Consultant"},
)

await Http.with_body(photo_bytes, "image/jpeg").post("https://api.example.com/photo")
```

### RFC 6570 URI Templates

Expand templated URLs cleanly with `with_url_parameters()`:

```python
res = await Http.with_url_parameters(
    {
        "endpoint": "https://swiftpy.dev",
        "page": "docs",
        "version": "0.4.7",
        "topic": "http-client",
    }
).get("{+endpoint}/{page}/{version}/{topic}")
```

### Multipart File Uploads

Attach raw bytes, strings, or open file streams (`open(..., "rb")` streams are read off the event loop via `asyncio.to_thread`):

```python
with open("photo.jpg", "rb") as photo:
    upload = (
        await Http.attach(
            "attachment",
            photo,
            "photo.jpg",
            {"Content-Type": "image/jpeg"},
        ).post("https://api.example.com/attachments", {"caption": "Profile"})
    )
```

---

## Headers, Authentication, Timeouts & Debugging

```python
# Headers (merge vs. full replace) & Accept helpers
res = await (
    Http.with_headers({"X-First": "foo", "X-Second": "bar"})
    .accept_json()
    .get("https://api.example.com/users")
)

replaced = await (
    Http.with_headers({"X-Original": "foo"})
    .replace_headers({"X-Replacement": "bar"})
    .accept("application/vnd.api+json")
    .post("https://api.example.com/users", {"name": "Taylor"})
)

# Authentication helpers
await Http.with_basic_auth("taylor@example.com", "secret").post("https://api.example.com/login")
await Http.with_digest_auth("taylor@example.com", "secret").post("https://api.example.com/digest")
await Http.with_token("api-token").post("https://api.example.com/items")

# Timeouts (seconds) — raises ConnectionException when exceeded
await Http.timeout(3).connect_timeout(1.5).get("https://api.example.com/slow")
```

To inspect an outgoing request during local development without sending it over the network, chain `.dd()` (which redacts credentials/tokens, logs to `stderr`, and halts via `DumpAndDie` — silenced in production):

```python
await Http.dd().with_token("secret").get("https://api.example.com/debug")
```

---

## Retries & Error Handling

### Automatic Retries

`retry(times, sleep_milliseconds=0, when=None, *, throw=True)` retries connection errors and `4xx`/`5xx` HTTP responses using non-blocking backoff (milliseconds):

```python
# Retry up to 3 attempts, waiting 100 ms between attempts
res = await Http.retry(3, 100).post("https://api.example.com/orders", {"id": 1})

# Dynamic backoff delay in milliseconds
res = await Http.retry(3, lambda attempt, _exc: attempt * 100).post("https://api.example.com/orders")

# Explicit millisecond sleep schedule ([100, 200] makes up to 3 total attempts)
res = await Http.retry([100, 200]).post("https://api.example.com/orders")
```

Provide a sync or async `when(exc, request)` callback to retry selectively or refresh credentials on the execution-scoped `PendingRequest`:

```python
async def refresh_on_401(exc: Exception, req: PendingRequest) -> bool:
    if not isinstance(exc, RequestException) or exc.response.status() != 401:
        return False
    req.with_token(await fetch_fresh_token())
    return True

res = await Http.with_token(token).retry(2, 0, refresh_on_401).post("https://api.example.com/items")

# Return the last HttpResponse instead of raising RequestException on HTTP error
last = await Http.retry(3, 100, throw=False).post("https://api.example.com/items")
```

### Handling Failed Responses & Exception Truncation

By default, `4xx`/`5xx` responses return an `HttpResponse` instead of raising. Opt into `RequestException` explicitly when desired:

```python
res = await Http.post("https://api.example.com/items", {"name": "widget"})

res.on_error(lambda r: print("Failed:", r.status()))
await res.on_error_async(async_audit_log)

data = res.throw().json()
res.throw(lambda response, exc: logger.warning("Status %s", response.status()))

res.throw_if(should_fail)
res.throw_if(lambda r: r.status() == 409)
res.throw_unless(should_allow)
res.throw_if_status(403)
res.throw_unless_status(200)
res.throw_if_server_error()
res.throw_if_client_error()
```

`RequestException` messages truncate upstream response bodies at `120` characters by default. Customize globally inside `AppServiceProvider.boot()` or per request:

```python
# In app/providers/app_service_provider.py -> boot():
RequestException.truncate_at(240)
RequestException.dont_truncate()

# Per request:
await Http.truncate_exceptions_at(240).post("https://api.example.com/items")
await Http.dont_truncate_exceptions().post("https://api.example.com/items")
```

---

## Global & Per-Request Middleware, Options & Macros

Configure global middleware, client options, and reusable service macros inside `AppServiceProvider.boot()`:

```python
from swiftpy import Http, HttpRequest, HttpResponse, ServiceProvider
from swiftpy.support.dates import now


class AppServiceProvider(ServiceProvider):
    def register(self) -> None:
        pass

    def boot(self) -> None:
        Http.global_request_middleware(
            lambda req: req.with_header("User-Agent", "ExampleApplication/1.0")
        )
        Http.global_response_middleware(
            lambda res: res.with_header("X-Finished-At", now().isoformat())
        )
        Http.global_options({"allow_redirects": False})

        Http.macro(
            "github",
            lambda: Http.with_headers({"X-Example": "example"}).base_url("https://api.github.com"),
        )
```

Anywhere in your routes or services:

```python
repo = await Http.github().get("/repos/obrainwave/swiftpy")
# For strict static type checkers (mypy / pyrefly), prefer explicit macro dispatch:
repo_typed = await Http.call_macro("github").get("/repos/obrainwave/swiftpy")
custom = await Http.with_options({"debug": True}).get("https://api.example.com/users")
```

> [!NOTE]
> Register `Http.macro()`, `Http.global_options()`, and global middleware inside `ServiceProvider.boot()` (or `register()`), not at module import time, so they bind to the application's container-scoped `HttpClientManager` rather than the standalone fallback manager.

> [!IMPORTANT]
> `with_options()` and `global_options()` validate against an explicit allowlist (`follow_redirects`, `allow_redirects`, `max_redirects`, `verify`, `cert`, `proxy`, `http2`, `trust_env`, `limits`, `timeout`, `connect_timeout`, `cookies`, `debug`, `transport`) and raise `ValueError` on unknown keys.

---

## Concurrent Requests: `Http.pool()` & `Http.batch()`

### Request Pooling (`Http.pool`)

Execute multiple outbound requests concurrently with bounded worker concurrency:

```python
responses = await Http.pool(
    lambda pool: [
        pool.as_("first").with_headers({"X-Example": "example"}).get("https://api.example.com/first"),
        pool.as_("second").get("https://api.example.com/second"),
        pool.as_("third").get("https://api.example.com/third"),
    ],
    concurrency=5,
)

if isinstance(responses["first"], ConnectionException):
    ...
elif isinstance(responses["first"], HttpResponse) and responses["first"].failed():
    ...
```

> [!NOTE]
> `pool()` cannot be chained *after* `Http.with_headers(...)` — configure headers, timeouts, retries, or middleware on each request inside the pool builder callback.

### Request Batching & Deferred Batches (`Http.batch`)

`Http.batch()` adds lifecycle callbacks (`before`, `progress`, `then`, `catch`, `finally_`), progress counters, and post-response `defer()`:

```python
results = (
    await Http.batch(
        lambda batch: [
            batch.as_("first").get("https://api.example.com/first"),
            batch.as_("second").get("https://api.example.com/second"),
        ]
    )
    .before(lambda b: logger.info("Starting %d requests", b.total_requests))
    .progress(lambda b, key, res: logger.info("Done %s (%d left)", key, b.pending_requests))
    .then(lambda b, all_res: logger.info("All %d succeeded", len(all_res)))
    .catch(lambda b, key, err: logger.warning("Failed %s", key))
    .finally_(lambda b, all_res: logger.info("Finished (failures=%s)", b.has_failures()))
    .concurrency(5)
    .send()
)
```

Once `.send()` or `.defer()` is invoked, attempting to mutate the batch or add requests raises `BatchInProgressException`. Inspect batch state inside callbacks via:

- `batch.total_requests`, `batch.pending_requests`, `batch.failed_requests`
- `batch.processed_requests()`, `batch.finished()`, `batch.has_failures()`

Inside an HTTP route handler, `QueueWorker` job, or `deferred_scope()`, call `.defer()` instead of `.send()` to dispatch the batch strictly *after* the HTTP response has been transmitted to the client:

```python
Http.batch(
    lambda batch: [
        batch.post("https://hooks.example.com/analytics", {"event": "signup"}),
        batch.post("https://hooks.example.com/crm", {"user_id": 42}),
    ]
).then(lambda _b, _res: logger.info("Webhooks delivered")).defer()
```

---

## Testing with `Http.fake()`

`Http.fake()` swaps outbound HTTP transport with a task-local `ContextVar` test double (`HttpFake`), safe across concurrent async tests:

```python
with Http.fake(
    {
        "github.com/*": Http.response({"repo": "swiftpy"}, status=200),
        "https://api.example.com/retry": Http.sequence()
        .push_status(503)
        .push({"ok": True}, status=200),
    }
).prevent_stray_requests() as fake:
    res = await Http.get("https://github.com/obrainwave/swiftpy")
    assert res["repo"] == "swiftpy"

    fake.assert_sent(lambda req: "github.com" in req.url())
    fake.assert_not_sent(lambda req: req.method() == "DELETE")
    fake.assert_sent_count(1)
```

---

## Important Defaults & Production Safeguards

1. **URL Scheme, Cookie Isolation & Redirect Safeguards:** Outbound URLs and every followed redirect hop allow only `http://` and `https://` (`file://`, `ftp://`, `gopher://`, protocol-relative `//`, and ASCII control characters fail immediately with `ValueError` or `ConnectionException`). The shared `HttpClientManager` pool uses a stateless cookie jar so `Set-Cookie` headers never bleed across unrelated requests, and strips `Authorization`, `Cookie`, `Proxy-Authorization`, `X-Api-Key`, `X-Auth-Token`, `X-Access-Token`, and `Api-Key` headers on cross-origin redirects or HTTPS → HTTP downgrades. Scheme checks do **not** filter loopback, private, or link-local IP addresses on their own—when fetching user-supplied URLs, enforce host/IP allowlisting before calling `Http`.
2. **Credential Redaction:** `Http.dd()`, `Http.dump()`, `with_options({"debug": True})`, `ConnectionException`, `RequestException`, and `HttpFake` diagnostics mask `Authorization`, `Cookie`, `Set-Cookie`, `X-Api-Key`, Basic/Digest auth credentials, `user:pass@` URL userinfo, and sensitive query parameters (`api_key`, `token`, `access_token`, `secret`, `password`, etc.).
3. **Production Error Isolation:** `RequestException`, `ConnectionException`, and `BatchInProgressException` inherit from `HttpClientException(Exception)` rather than ASGI `HttpException`, so unhandled upstream errors are masked cleanly in production instead of leaking upstream status codes or response bodies to clients.
4. **Streams & Memory Buffering:** Open streams passed to `with_body()` or `attach()` are read asynchronously via `asyncio.to_thread()` and buffered once per execution so retries can replay payloads cleanly. Avoid attaching very large streams when buffering into memory is unsuitable.
5. **Concurrency & Cancellation:** Shared `PendingRequest` templates are cloned per execution (`when(exc, req)` inside `retry` mutates only the in-flight attempt); `Http.fake()` and `Sleep.fake()` use `ContextVar` isolation; `asyncio.CancelledError` cancels active pool/batch workers and propagates immediately.
6. **Long-Running Fan-Outs:** `HttpBatch.defer()` keeps the ASGI worker request lifecycle open post-response until the deferred batch completes (it is **not** a durable background queue that survives immediate worker shutdown). For slow or durable external webhook fan-outs, dispatch a background `Job` via `QueueDispatcher`.

---

## Next Step

Explore [Helpers & Support Utilities](2026-11-15-helpers-and-support-utilities.md) or [Developer CLI & Testing Utilities](2026-11-19-cli-and-testing.md).
