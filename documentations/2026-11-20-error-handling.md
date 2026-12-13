# Error Handling & Exceptions

## Introduction

SwiftPY configures exception reporting, log throttling, contextual metadata, JSON vs. HTML negotiation, custom rendering, and response post-processing through `ExceptionHandler` (attached at `app.exception_handler`) and `app.with_exceptions(...)`:

```python
from swiftpy import (
    Application,
    HttpException,
    Limit,
    Lottery,
    Request,
    Response,
    ShouldntReport,
    abort,
    areport,
    report,
)
from swiftpy.http.exceptions import (
    BadRequestError,       # 400
    UnauthorizedError,     # 401
    ForbiddenError,        # 403
    NotFoundError,         # 404
    MethodNotAllowedError, # 405
    PayloadTooLargeError,  # 413
    ValidationError,       # 422
    TooManyRequestsError,  # 429
    InternalServerError,   # 500
)
from swiftpy.validation import ValidationException
```

Every newly generated SwiftPY project also ships with `app/http/handler/exceptions.py` (`register_exception_handlers(app)`), which works seamlessly alongside `app.with_exceptions(...)`.

---

## Configuring Exception Handling (`app.with_exceptions`)

Call `app.with_exceptions(...)` in `main.py` or inside `register_exception_handlers(app)` in `app/http/handler/exceptions.py` to configure reporting, context, throttling, and custom renderers fluently on `app.exception_handler`:

```python
# main.py or app/http/handler/exceptions.py
from swiftpy import Application, ExceptionHandler, Limit, Request, Response, json_response

app = Application()


def configure_exceptions(exceptions: ExceptionHandler) -> None:
    exceptions.dont_report_duplicates()
    exceptions.dont_report([InvalidOrderException])
    exceptions.level(DatabaseConnectionError, "critical")

    exceptions.context(lambda: {"region": "eu-west-1"})

    exceptions.throttle(lambda exc: (
        Limit.per_minute(100)
        if isinstance(exc, ThirdPartyTimeoutError)
        else Limit.none()
    ))

    def report_billing(exc: BillingError) -> None:
        billing_tracker.capture(exc)

    exceptions.report(report_billing)


app.with_exceptions(configure_exceptions)
```

`app.with_exceptions(callback)` returns `app` so configuration chains naturally with startup/router setup.

---

## Built-In Framework Exceptions & Automatic Mapping

| Exception | HTTP Status | Default JSON Body | Typical Use |
|---|---|---|---|
| `ModelNotFoundError`, `RecordNotFoundError` | `404` | `{"detail": exc.message}` | ORM / QueryBuilder `find_or_fail` failures |
| `ValidationException`, `ValidationError`, `FileValidationError` | `422` | `{"errors": ...}` (or single-error shape below) | Validation / upload validation failure |
| `BadRequestError` | `400` | `{"detail": exc.message}` | Malformed input or invalid client parameters |
| `UnauthorizedError` | `401` | `{"detail": exc.message}` | Missing or rejected credentials |
| `ForbiddenError` | `403` | `{"detail": exc.message}` | Authenticated user lacks authorization |
| `NotFoundError` | `404` | `{"detail": exc.message}` | Missing resource or unmatched route |
| `MethodNotAllowedError` | `405` | `{"detail": exc.message}` (+ `Allow` header) | Wrong HTTP verb on a matched path |
| `PayloadTooLargeError` | `413` | `{"detail": exc.message}` | Body exceeds configured byte limit |
| `TooManyRequestsError` | `429` | `{"detail": exc.message}` | Rate limit exceeded |
| `InternalServerError` | `500` | `{"detail": "Internal Server Error"}` when `debug=False` | Unexpected server failure |
| `HttpException` (any subclass or `abort()`) | `exc.status_code` | `{"detail": exc.message}` (masked if `>= 500` and `not debug`) | Custom HTTP errors |

When the incoming request expects HTML (`request.prefers_html()` and not `request.expects_json()`), SwiftPY renders published/custom templates from `views/errors/` or built-in fallback HTML error pages instead of JSON (see [HTML Error Pages & Negotiation](#html-error-pages--content-negotiation)).

---

## Quick Errors with `abort()`

Use `abort(status_code, message=None, *, headers=None)` when you need an immediate HTTP error response inside a route, helper, or guard without defining a new exception class:

```python
from swiftpy import Request, abort


@app.post("/orders/{order_id}/cancel")
async def cancel_order(request: Request, order_id: int) -> dict[str, str]:
    order = await find_order(order_id)
    if order is None:
        abort(404)

    if order.user_id != request.state.get("user_id"):
        abort(403, "You do not own this order.")

    abort(409, "Shipped orders cannot be cancelled")
```

- `abort()` raises the matching typed `HttpException` subclass whenever one exists (`400 -> BadRequestError`, `401 -> UnauthorizedError`, `403 -> ForbiddenError`, `404 -> NotFoundError`, `405 -> MethodNotAllowedError`, `413 -> PayloadTooLargeError`, `429 -> TooManyRequestsError`, `500 -> InternalServerError`, or `HttpException` for other statuses such as `409`, `419`, `422`, `503`). Validation flows use `ValidationException` (or `ValidationError` for path coercion).
- Omitting `message` defaults to the standard HTTP reason phrase (`"Not Found"`, `"Forbidden"`, `"Conflict"`, etc.) via `http.HTTPStatus`.
- Passing an integer outside `100..599` (or a boolean) raises `ValueError`.
- Conditional helpers `abort_if(condition, status_code, message=None, *, headers=None)` and `abort_unless(condition, status_code, message=None, *, headers=None)` are exported from `swiftpy`, `swiftpy.http.exceptions`, and `swiftpy.core.exceptions`.

---

## Reporting Exceptions

### 1. Custom Reporting Callbacks (`exceptions.report(...)`)

Register custom logging/APM reporting hooks with `exceptions.report(...)`. SwiftPY infers the target exception class from the first parameter's type annotation (including unions such as `BillingError | TimeoutError`), or you can pass `(ExcType, handler)` explicitly:

```python
def configure_exceptions(exceptions: ExceptionHandler) -> None:
    def notify_tracker(exc: PaymentError) -> None:
        sentry_sdk.capture_exception(exc)

    # Stop default framework logging after notify_tracker runs:
    exceptions.report(notify_tracker).stop()
```

- **Stopping propagation:** Chain `.stop()` on the returned `ReportableHandler`, or `return False` from the reporting callback itself to suppress SwiftPY's default `Log`/`logger` entry (other earlier callbacks do not run once stopped).
- **Async callbacks & DI:** Reporting callbacks may be `def` or `async def`, accept zero arguments (`def ping(): ...`) or `(exc, ...)`, and resolve additional typed parameters (`Request` or container-bound services) via dependency injection.

### 2. Ignored Exceptions & `ShouldntReport`

By default, SwiftPY skips reporting routine client/validation exceptions (`NotFoundError`, `ModelNotFoundError`, `RecordNotFoundError`, `UnauthorizedError`, `AuthenticationError`, `ForbiddenError`, `MethodNotAllowedError`, `ValidationError`, `ValidationException`, `FileValidationError`, `TooManyRequestsError`, `DumpAndDie`, and `ClientDisconnect`) while still logging unexpected `500` errors and `BadRequestError` (`400`).

Customize ignored exceptions with:

- **`ShouldntReport` mixin:** Any exception inheriting from `ShouldntReport` is ignored during reporting without registering it manually:

  ```python
  from swiftpy import ShouldntReport

  class InvalidCouponError(ShouldntReport, Exception):
      pass
  ```

- **`exceptions.dont_report(ExcType | [ExcType, ...])`:** Ignore specific classes (and subclasses).
- **`exceptions.dont_report_when(predicate)`:** Ignore dynamically using sync/async `predicate(exc) -> bool`.
- **`exceptions.stop_ignoring(ExcType | [ExcType, ...])`:** Remove framework defaults or prior exclusions (for example, `exceptions.stop_ignoring(HttpException)` re-enables reporting for `404`/`401`/`403` `HttpException`s; `exceptions.stop_ignoring(ValidationException)` re-enables validation failure reporting).
- **`exceptions.dont_report_duplicates()`:** Deduplicate repeated reporting of the exact same exception instance across catch-and-rethrow or manual `report(exc)` calls (supports both normal exceptions and `__slots__` exceptions).

### 3. Log Levels (`exceptions.level`) & Structured Context

Override the log severity used by SwiftPY's default error logger for specific exception hierarchies:

```python
exceptions.level(DatabaseConnectionError, "critical")
exceptions.level(DeprecationWarningException, logging.WARNING)
```

Global context callbacks (`exceptions.context(...)`, sync or async) and per-exception `def context(self) -> dict[str, Any]` (or `async def context(self)`) methods merge automatically into structured log metadata alongside request details (`method`, `path`, and authenticated `user_id` if present):

```python
class OrderSyncError(Exception):
    def __init__(self, order_id: int) -> None:
        self.order_id = order_id
        super().__init__(f"Sync failed for order {order_id}")

    def context(self) -> dict[str, object]:
        return {"order_id": self.order_id}
```

### 4. Manual Non-Blocking Reporting (`report()` & `areport()`)

Report recoverable errors to the active application `ExceptionHandler` without aborting the response:

```python
from swiftpy import areport, report


async def sync_inventory(item_id: int) -> None:
    try:
        await external_inventory.push(item_id)
    except InventoryClientError as exc:
        await areport(exc)  # Runs all hooks, throttling, deduplication, and context collection

    # Or from synchronous helpers (or string messages wrapped in RuntimeError):
    report("Fallback inventory cache used")
```

- Inside an active asyncio event loop, sync `report(exc)` runs sync fast-paths inline and schedules any async reporting/context/throttle work as a tracked background task drained cleanly during `Application.shutdown()`. Use `await areport(exc)` when writing inside `async def` code and awaiting completion directly is desired.

---

## Throttling & Sampling Reported Exceptions

Prevent alert storms by returning a `Lottery` or `Limit` (including `Limit.none()`) from `exceptions.throttle(...)`, inspected against the `RateLimiter` store when using `Limit`:

```python
from swiftpy import ExceptionHandler, Limit, Lottery


def configure_exceptions(exceptions: ExceptionHandler) -> None:
    def decide_throttle(exc: Exception) -> Lottery | Limit:
        if isinstance(exc, NonCriticalCacheMiss):
            # Sample 1 in 1,000 occurrences via CSPRNG Lottery
            return Lottery.odds(1, 1000)

        if isinstance(exc, UpstreamGatewayTimeout):
            # Report at most 100 times per minute (partitioned by exception class or custom .by(key))
            return Limit.per_minute(100).by(f"gateway:{exc.provider}")

        return Limit.none()

    exceptions.throttle(decide_throttle)
```

- Returning `None` from a throttle callback lets subsequent registered throttle callbacks decide; returning `Limit.none()` (`Unlimited`) allows reporting without rate limiting. Async throttle callbacks returning `Lottery | Limit | None` are also supported.

---

## Reportable & Renderable Exceptions (with DI)

Domain exceptions can own their own reporting and HTTP rendering directly via `.report(...)` and `.render(...)` methods. Return `False` from `report()` to fall through to SwiftPY's default logging, or return `None` / `False` from `render()` to fall through to default rendering:

```python
from swiftpy import HttpException, Request, Response, json_response


class InvalidOrderError(HttpException):
    status_code = 422
    message = "Order cannot be processed."

    def __init__(self, order_id: int, telemetry: TelemetryClient | None = None) -> None:
        self.order_id = order_id
        super().__init__(status_code=422, message=f"Order {order_id} is invalid")

    async def report(self, telemetry: TelemetryClient) -> bool | None:
        await telemetry.track_invalid_order(self.order_id)
        return None  # Suppresses default framework log; return False to also emit default log

    def render(self, request: Request) -> Response:
        return json_response(
            {"error": "invalid_order", "order_id": self.order_id},
            status_code=422,
        )
```

Both `exc.report(...)` and `exc.render(...)` resolve typed parameters (`Request` and services registered in the application `Container`) automatically.

---

## Rendering & Customizing Exception Responses

### 1. Callback Renderers (`exceptions.render`) & Route Decorators

Register global or exception-specific render callbacks in `with_exceptions(...)` using `exceptions.render(...)`:

```python
def configure_exceptions(exceptions: ExceptionHandler) -> None:
    def render_not_found(exc: NotFoundError, request: Request) -> Response | None:
        if request.is_("api/*"):
            return json_response({"message": "Record not found."}, status_code=404)
        return None  # Fall back to default HTML/JSON rendering

    exceptions.render(render_not_found)
```

Existing `@app.exception_handler(ExcType)` and `@app.exception_handler_for(ExcType)` decorators in `app/http/handler/exceptions.py` also continue to work identically and share MRO-specific matching (`type(exc).__mro__`). Handlers accept `async def` or `def`, `(request, exc)` or `(exc, request)` (plus container DI on `exceptions.render(...)`), and returning a `Response` sends it verbatim while returning JSON-serializable data wraps it in `json_response(...)`.

### 2. Customizing Every Final Error Response (`exceptions.respond`)

Modify headers or inspect any exception response produced by SwiftPY or your custom renderers using `exceptions.respond(...)`:

```python
def configure_exceptions(exceptions: ExceptionHandler) -> None:
    def customize_error_response(response: Response, exc: Exception, request: Request) -> Response:
        response.headers["X-Error-Type"] = type(exc).__name__
        if response.status_code == 419:
            return json_response({"message": "The page expired, please try again."}, status_code=419)
        return response

    exceptions.respond(customize_error_response)
```

---

## HTML Error Pages & Content Negotiation

### 1. API-First Negotiation & `should_render_json_when`

Because SwiftPY is API-first, default error responses render as JSON unless:

1. A `exceptions.should_render_json_when(predicate)` callback returns a boolean (`True` for JSON, `False` for HTML, `None` to defer to later/default checks), **or**
2. The client explicitly prefers HTML (`request.prefers_html()` and not `request.expects_json()`).

To force JSON unconditionally for an API prefix regardless of browser `Accept` headers:

```python
exceptions.should_render_json_when(lambda req, _exc: True if req.is_("api/*") else None)
```

### 2. Publishing & Customizing Error Templates (`vendor:publish`)

SwiftPY ships clean, built-in HTML templates for `401`, `402`, `403`, `404`, `419`, `429`, `500`, `503`, plus status-family fallbacks `4xx` and `5xx`. To customize them for your application, publish them into `views/errors/`:

```bash
swiftpy vendor:publish --tag=swiftpy-errors
```

When rendering HTML errors, SwiftPY resolves templates in strict precedence order:

1. In **debug mode (`debug=True`)**, `5xx` errors (`status_code >= 500`) render SwiftPY's rich HTML diagnostic page displaying the exception class, message, and traceback so local development diagnostics are never hidden by published `500.html`/`5xx.html` views.
2. Custom application templates in `views/errors/` (or `resources/views/errors/`): exact `errors.<status>` first, then family fallback `errors.4xx` / `errors.5xx`.
3. SwiftPY's built-in templates: exact status template first, then built-in `4xx` / `5xx` fallback.

Templates receive `status_code`, `title`, and `exception` (with `exception.message` sanitized to `"Internal Server Error"` when `debug=False` and `status_code >= 500`).

---

## Declarative Custom HTTP Exceptions

Subclass `HttpException` with class attributes (`status_code`, `message`, optional `headers`) for clean reusable HTTP errors:

```python
from swiftpy import HttpException


class ResourceConflictException(HttpException):
    status_code = 409
    message = "Resource conflict"
```

- `raise ResourceConflictException()` -> `HTTP 409` `{"detail": "Resource conflict"}`
- `raise ResourceConflictException("Email already taken", headers={"X-Conflict-Key": "email"})` -> overrides default message and attaches headers.

---

## Validation Errors: Full Map vs. Single Error (`422`)

Two `422` validation exception types exist in SwiftPY:

- **`swiftpy.validation.ValidationException`** — Use this in application handlers and validation flows (`result.raise_if_failed()`, `.single()`, `.first_error()`, `.first_errors()`, `.to_dict()`, and `FormRequest`).
- **`swiftpy.core.exceptions.ValidationError`** (re-exported from `swiftpy.http.exceptions`) — Core exception used by router path parameter coercion (`PathParamCoercionError`) or manual `raise ValidationError(errors=...)` without helper methods.

When `ValidationException` is raised normally in JSON mode, SwiftPY returns:

```json
{
  "errors": {
    "email": ["The email field is required."],
    "password": ["The password field is required."]
  }
}
```

When configured for single-error mode—via `FormRequest.stop_on_first_error = True`, `await validate(..., stop_on_first_error=True)`, or `raise exc.single()`—SwiftPY renders:

```json
{
  "message": "The email field is required.",
  "field": "email"
}
```

---

## Debug vs. Production Behavior & Safeguards

- **Production (`debug=False`, default):**
  - Any unhandled exception and any `HttpException` with `status_code >= 500` masks `exc.message` to `"Internal Server Error"` across both JSON (`{"detail": "Internal Server Error"}`) and built-in/custom HTML error responses.
- **Development (`debug=True`):**
  - Unhandled JSON errors return `{"error": "Internal Server Error", "exception": "...", "message": "...", "traceback": [...]}`; browser HTML errors display structured diagnostics.
  - SwiftPY refuses to start with `ConfigurationError` if `debug=True` while `APP_ENV=production`.
- **Never catch bare `HttpException` inside broad service `try/except Exception:` blocks:** Re-raise `HttpException` (and `ShouldntReport`) rather than swallowing explicit HTTP errors into `500`.
- **`dd()` halts via `DumpAndDie(HttpException)` (`500`):** Debug output goes strictly to `sys.stderr` (silenced when `APP_ENV=production` and `APP_DEBUG=false`), never leaks dumped data into non-debug HTTP responses or custom base-class `HttpException` handlers, and is excluded from default error reporting.
- **`ClientDisconnect` passes through unlogged as an error:** Dropped client sockets during body reads or response streaming exit cleanly without false `500` log noise.
- **Non-blocking & concurrent safety:** Async `report()`, `context()`, `throttle()`, `render()`, and `should_render_json_when()` hooks execute on the active event loop without blocking, `report()` background tasks are tracked and drained cleanly on `Application.shutdown()`, and `RateLimiter` / `Lottery` test fakes use `ContextVar` isolation.

---

## Next Step

Continue to [Validation DSL & Form Requests](2026-11-15-validation-and-form-requests.md) to validate payloads declaratively with `FormRequest` or `await validate(request, rules)`.
