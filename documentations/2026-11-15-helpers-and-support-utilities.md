# Helpers & Support Utilities (`Arr`, `Number`, Path/URL, Flow, Value, Date & Crypt Helpers)

## Introduction

SwiftPY ships with a lightweight utility suite covering nested dictionaries/lists (`Arr`), locale-aware numbers/currencies (`Number`), filesystem paths, URL/redirect generation, flow control (`abort_if`, `throw_if`, `retry`, `@once`), value/date/request helpers (`blank`, `filled`, `literal`, `tap`, `atap`, `now`, `today`, `request`, `app`), debugging (`dump`, `dd`), encryption (`encrypt`, `decrypt`), strings, and password hashes.

All primary utilities are exported from `swiftpy.support`, `swiftpy.helpers`, and lazily from top-level `swiftpy`:

```python
from swiftpy import (
    Arr,
    Hash,
    Number,
    action,
    app_path,
    asset,
    base_path,
    blank,
    encrypt,
    filled,
    isset,
    now,
    once,
    pluralize,
    redirect,
    retry,
    snake_case,
    tap,
)
```

> **Note:** SwiftPY's `Arr` facade uses Pythonic `snake_case` method names, treats Python `str` and `bytes` strictly as scalar values (never exploding strings into character lists), and isolates mutation to four explicit in-place mutators (`set`, `forget`, `pull`, `push`).

---

## Dictionary & List Helpers (`Arr`)

### 1. Dot-Notation Retrieval & Typed Guards

Use `Arr.get()`, `Arr.dict()`, `Arr.list()`, `Arr.exists()`, `Arr.has()`, `Arr.has_all()`, and `Arr.has_any()` to read deeply nested payloads safely:

```python
from swiftpy import Arr

payload = {
    "name": "Joe",
    "languages": ["Python", "SQL"],
    "products": {"desk": {"price": 100, "discount": None}},
}

# Dot-notation retrieval with default fallback
price = Arr.get(payload, "products.desk.price")            # 100
shipping = Arr.get(payload, "products.desk.shipping", 0)  # 0
# Explicit None is preserved rather than replaced by default
discount = Arr.get(payload, "products.desk.discount", 0)  # None

# Strict typed dict & list assertions (raises TypeError on wrong type or missing key)
langs = Arr.list(payload, "languages")          # ["Python", "SQL"]
desk = Arr.dict(payload, "products.desk")       # {"price": 100, "discount": None}
# Arr.dict(payload, "name")                     # raises TypeError
# Arr.list(payload, "name")                     # raises TypeError

# Direct top-level key existence (no dot-splitting)
Arr.exists(payload, "name")                     # True
Arr.exists(payload, "products.desk")            # False

# Dot-notation existence checks (True even when the stored value is None)
Arr.has(payload, "products.desk.discount")      # True
Arr.has_all(payload, ["name", "languages"])     # True
Arr.has_any(payload, ["missing", "products.desk.price"])  # True
```

### 2. In-Place Dot-Notation Mutations

Only **four** `Arr` methods mutate their target container in place (raising `TypeError` on immutable `tuple` or `MappingProxyType`):

```python
from swiftpy import Arr

state: dict[str, object] = {"products": {"desk": {"price": 100}}}

# Set nested key, creating intermediate dicts automatically
Arr.set(state, "products.desk.price", 200)
Arr.set(state, "office.room.capacity", 6)

# Push one or more values onto a nested list (creates intermediate dicts & leaf list)
Arr.push(state, "office.furniture", "Desk")
Arr.push(state, "office.furniture", "Chair", "Lamp")

# Retrieve and remove a nested key
price = Arr.pull(state, "products.desk.price")  # 200 (removed from state)
missing = Arr.pull(state, "products.desk.sku", "N/A")  # "N/A"

# Remove one or multiple dot-paths (sibling list indices are removed safely in reverse order)
Arr.forget(state, ["products.desk", "office.furniture.0"])
```

### 3. Structural Reshaping & Wrapping

All reshaping operations return new containers and leave inputs unmodified:

```python
from swiftpy import Arr

# Collapse one level of nested lists OR nested dicts
Arr.collapse([[1, 2, 3], [4, 5, 6], [7, 8, 9]])
# [1, 2, 3, 4, 5, 6, 7, 8, 9]

Arr.collapse([{"role": "user"}, {"active": True, "role": "admin"}])
# {"role": "admin", "active": True}

# Cartesian product across sequences or across mappings
Arr.cross_join([1, 2], ["a", "b"])
# [[1, "a"], [1, "b"], [2, "a"], [2, "b"]]

Arr.cross_join([1, 2], ["a", "b"], ["I", "II"])
# [[1, "a", "I"], [1, "a", "II"], ..., [2, "b", "II"]]

Arr.cross_join({"env": "prod"}, {"region": "us-east", "tier": "pro"})
# [{"env": "prod", "region": "us-east"}, {"env": "prod", "tier": "pro"}]

# Split a dict into (keys, values)
keys, values = Arr.divide({"name": "Desk", "price": 100})
# keys = ["name", "price"], values = ["Desk", 100]

# Recursively flatten nested dicts and iterables (cycle-guarded)
Arr.flatten({"name": "Joe", "languages": ["Python", "SQL"]})
# ["Joe", "Python", "SQL"]

Arr.flatten([[1, 2], [3, [4, 5]]], depth=1)
# [1, 2, 3, [4, 5]]

# Normalize arbitrary values to a list without breaking strings or existing lists
Arr.wrap("SwiftPY")     # ["SwiftPY"]
Arr.wrap(None)          # []
Arr.wrap({"id": 1})     # [{"id": 1}]
```

### 4. Filtering, Selecting & Plucking

Filter mappings/lists or project nested fields from dictionaries, `Model` / `ModelCollection` batches, `BaseSchema`, `ValidatedData`, or dataclasses without mutating inputs:

```python
from swiftpy import Arr

item = {"name": "Desk", "price": 100, "orders": 10}

# Key projection & exclusion (dot-notation supported in except_)
Arr.only(item, ["name", "price"])     # {"name": "Desk", "price": 100}
Arr.except_(item, ["price"])          # {"name": "Desk", "orders": 10}

# Exclude specific values (use strict=True to distinguish 1 from True / 0 from False)
Arr.except_values(["foo", "bar", "baz", "qux"], ["foo", "baz"])  # ["bar", "qux"]
Arr.except_values([0, False, 1, True], [1], strict=True)         # [0, False, True]

# Strip None values while preserving 0, False, "", [], {}
Arr.where_not_null([0, None, False, ""])          # [0, False, ""]
Arr.where_not_null({"a": 0, "b": None})           # {"a": 0}

# Extract nested values across dicts, ORM Models, or BaseSchemas
devs = [
    {"developer": {"id": 1, "name": "Taylor"}},
    {"developer": {"id": 2, "name": "Abigail"}},
]
Arr.pluck(devs, "developer.name")                 # ["Taylor", "Abigail"]
Arr.pluck(devs, "developer.name", "developer.id") # {1: "Taylor", 2: "Abigail"}

# Project selected keys from each record (omitting absent keys cleanly)
products = [
    {"id": 1, "name": "Desk", "price": 200},
    {"id": 2, "name": "Table", "price": 150},
]
Arr.select(products, ["name", "price"])
# [{"name": "Desk", "price": 200}, {"name": "Table", "price": 150}]
```

### 5. Predicates & Functional Transforms

All callback methods inspect synchronous callable arity once and support both 1-argument `(value)` and 2-argument `(value, key_or_index)` callbacks:

```python
from swiftpy import Arr

# Truth tests (short-circuiting)
Arr.every([1, 2, 3], lambda i: i > 0)             # True
Arr.some([1, 2, 3], lambda i: i > 2)              # True

# First and last matching items (with optional default)
Arr.first([100, 200, 300], lambda v, k: v >= 150)            # 200
Arr.last([100, 200, 300, 110], lambda v, k: v >= 150)        # 300
Arr.first([], lambda v: v > 0, "fallback")                   # "fallback"

# Map values (preserves dict keys; returns new list for sequences)
Arr.map({"first": "james", "last": "kirk"}, lambda v, k: v.capitalize())
# {"first": "James", "last": "Kirk"}

# Spread nested tuples/sequences (*item) or mappings (**item) strictly into callbacks.
# Tip: use fixed tuples with lambdas (or typed def callbacks for dynamic list/dict chunks)
# for full strict-mypy and Pyrefly parameter inference.
Arr.map_spread([(0, 1), (2, 3), (4, 5)], lambda even, odd: even + odd)
# [1, 5, 9]

def multiply_xy(x: int, y: int) -> int:
    return x * y

Arr.map_spread({"p1": {"x": 2, "y": 3}}, multiply_xy)
# {"p1": 6}

# Reject matching items & partition into (passed, failed)
Arr.reject([100, "200", 300, "400"], lambda v, k: isinstance(v, str))
# [100, 300]

under_three, three_or_above = Arr.partition([1, 2, 3, 4, 5], lambda i: i < 3)
# ([1, 2], [3, 4, 5])
```

### 6. Sorting, Slicing, Sampling, Joining & Query Strings

```python
from swiftpy import Arr

# Stable ascending & descending value sorting (returns new list or key-ordered dict)
Arr.sort(["Desk", "Table", "Chair"])               # ["Chair", "Desk", "Table"]
Arr.sort_desc(["Desk", "Table", "Chair"])          # ["Table", "Desk", "Chair"]
Arr.sort([{"name": "Desk"}, {"name": "Chair"}], lambda v: v["name"])
# [{"name": "Chair"}, {"name": "Desk"}]

# Take from start (limit >= 0) or end (limit < 0)
Arr.take([0, 1, 2, 3, 4, 5], 3)                    # [0, 1, 2]
Arr.take([0, 1, 2, 3, 4, 5], -2)                   # [4, 5]

# Random sampling and non-mutating shuffle (optional isolated seed; non-cryptographic PRNG)
Arr.random([1, 2, 3, 4, 5])                        # single random element
Arr.random([1, 2, 3, 4, 5], 2)                     # 2-element list sample
Arr.random({"a": 1, "b": 2}, 1, preserve_keys=True)
Arr.shuffle([1, 2, 3, 4, 5])                       # new shuffled list

# Security note: Arr.random() and Arr.shuffle() use Python's Mersenne Twister
# (random.Random). Never use them for auth tokens, OTPs, API keys, or CSRF secrets;
# use Python's stdlib `secrets` module instead.

# Join elements with optional final Oxford-style separator
Arr.join(["Tailwind", "Alpine", "Laravel", "Livewire"], ", ", ", and ")
# "Tailwind, Alpine, Laravel, and Livewire"

# RFC 3986 bracketed query string encoding
Arr.query({"name": "Taylor", "order": {"column": "created_at", "direction": "desc"}})
# "name=Taylor&order%5Bcolumn%5D=created_at&order%5Bdirection%5D=desc"
```

---

## Behavioral Contracts & Design Decisions

SwiftPY adapts Laravel's PHP `Arr` helpers to Python's explicit `dict` / `list` semantics. These behaviors are guaranteed by the test and typing suites:

| Method | Exact Python Behavioral Contract |
|---|---|
| `dict()` / `list()` | Accepts native `dict` / `list` and their subclasses (`ValidatedData`, `ModelCollection`). Rejects `MappingProxyType`, `tuple`, `None`, wrong container kinds, and missing keys (without a valid `dict`/`list` `default`) with `TypeError`. |
| `collapse()` | Collapses one level of mappings into a `dict` (later keys overwrite earlier keys) or non-string iterables into a `list`. Scalar items (including `str` and `bytes`) are skipped. Mixing mappings and iterables in one call raises `TypeError`. |
| `cross_join()` | Returns `list[list]` when all inputs are non-string iterables, or `list[dict]` (combining one `(k, v)` entry from each mapping, later keys winning on collision) when all inputs are mappings. Mixing mappings and sequences raises `TypeError`; `0` arguments returns `[[]]`; any empty input yields `[]`. |
| `exists()` | Performs direct top-level lookup only (**no** dot splitting; use `has()` for nested paths). Accepts non-negative `int` indices on sequences (`bool` and negative indices return `False`). Returns `True` even when the stored value is `None`. |
| `has()` / `has_all()` / `has_any()` | `has()` and `has_all()` require `data` to be non-empty and **every** specified key/dot-path to exist; `has_any()` requires **at least one** to exist. Checks literal keys before dot traversal, treats stored `None` values as existing, and returns `False` for empty `keys`. |
| `except_()` | Pure and non-mutating. Supports dot-notation paths on both mappings and sequences, uses path-keyed copy-on-write cloning (isolating aliased sub-containers and preserving untouched sibling references and nested `tuple` types), and removes sibling list indices in descending order. |
| `set()` / `push()` / `pull()` | Mutate only mutable dicts and `MutableSequence` containers (such as `list` and `UserList`). Reject immutable nested containers (`MappingProxyType`, `tuple`) with `TypeError` instead of silently clobbering or skipping removal. `set()` always splits dot paths; `get()` checks literal keys before dot paths. |
| `pluck()` / `select()` | Missing paths resolve to `None` in `pluck()` and are omitted in `select()`. When `key` is provided in `pluck()`, later entries with duplicate keys (including duplicate `None` keys) overwrite earlier entries. Respects `Model.__hidden__` (including `make_visible()`/`make_hidden()`), gives declared columns precedence over `_pivots`, blocks `_`-prefixed private attributes, and avoids triggering ORM lazy loads. |
| `map_spread()` | Strictly spreads each nested item via `*item` (non-string iterables) or `**item` (mappings) without guessing trailing key arguments; mismatched item arities raise `TypeError`. Fixed 0–5-tuples infer unannotated lambda parameter types in `mypy` and Pyrefly; use typed `def` callbacks for dynamic `list`/`dict` chunks. |
| `random()` | Returns a single scalar value when `number=None` (passing `preserve_keys=True` with `number=None` raises `ValueError`). When `number` is given (even `number=1`), always returns a `list` (or `dict` when `preserve_keys=True` on a mapping) sampled without position replacement. Uses a non-cryptographic PRNG (`random.Random`); do not use for security secrets. |
| `sort()` / `sort_desc()` | Pure stable sort (`list` or key-ordered `dict` sorted by value, preserving keys and relative order on ties). Accepts `None`, dot-path `str`, or 1-arg / 2-arg `(value, key)` callbacks, and raises `TypeError` explicitly on incomparable values (such as mixed `int`/`str` or unguarded `None`). |
| `flatten()` / `query()` | Iterative (stack-safe against deeply nested payloads) and cycle-guarded (`ValueError`). `flatten()` supports `depth=None`/`math.inf` (complete), `depth=0` (top-level), or `depth >= 1` without splitting `str`/`bytes`. `query()` emits RFC 3986 bracketed parameters, percent-encodes `bytes`/`bytearray`/`memoryview`, encodes booleans as `1`/`0`, skips `None`, and rejects unordered sets/iterators with `TypeError`. |

---

## Number Formatting & Parsing Helpers (`Number`)

`Number` provides pure-Python, standard-library-only locale formatting, ISO-4217 currency rendering, short-scale abbreviations, file sizes, localized parsing, ordinals, English spelling, and trailing-zero trimming—without calling OS `locale.setlocale()` or requiring third-party CLDR/ICU packages.

### 1. Formatting, Currency & Trimming

```python
from decimal import Decimal
from swiftpy import Number

# Locale-aware number formatting (exact Decimal ROUND_HALF_UP rounding)
Number.format(100000)                           # "100,000"
Number.format(100000, precision=2)              # "100,000.00"
Number.format(100000.123, max_precision=2)      # "100,000.12"
Number.format(100000, locale="de")              # "100.000"

# ISO-4217 currency formatting (`in_` replaces PHP keyword `in`)
Number.currency(1000)                           # "$1,000.00"
Number.currency(1000, in_="EUR")                # "€1,000.00"
Number.currency(1000, in_="EUR", locale="de")   # "1.000,00 €"
Number.currency(1000, in_="EUR", locale="de", precision=0)  # "1.000 €"
Number.currency(1000, in_="JPY")                # "¥1,000"

# Strip trailing decimal zeros (preserves Decimal fixed-point precision)
Number.trim(12.0)                               # 12 (int)
Number.trim(12.30)                              # 12.3 (float)
Number.trim(Decimal("1200.00"))                 # Decimal("1200")
```

### 2. Abbreviations, Human Scales & File Sizes

```python
from swiftpy import Number

# Short abbreviations & human-readable scale words (auto-promotes on rounding)
Number.abbreviate(1000)                         # "1K"
Number.abbreviate(489939)                       # "490K"
Number.abbreviate(1230000, precision=2)         # "1.23M"

Number.for_humans(1000)                         # "1 thousand"
Number.for_humans(489939)                       # "490 thousand"
Number.for_humans(1230000, precision=2)         # "1.23 million"

# 1024-based binary byte sizes (B through YB)
Number.file_size(1024)                          # "1 KB"
Number.file_size(1024 * 1024)                   # "1 MB"
Number.file_size(1024, precision=2)             # "1.00 KB"
Number.file_size(1536, max_precision=2)         # "1.5 KB"
```

### 3. Localized Parsing, Ordinals & English Spelling

```python
from swiftpy import Number

# Strict localized numeric parsing (raises ValueError on malformed input)
Number.parse("10,123", locale="en")             # 10123.0
Number.parse("10,123", locale="fr")             # 10.123
Number.parse_int("10.123")                      # 10
Number.parse_int("10,123", locale="fr")         # 10

# Ordinals (English + localized rules such as de, fr, es, it, pt, nl, sv, ja)
Number.ordinal(1)                               # "1st"
Number.ordinal(2)                               # "2nd"
Number.ordinal(21)                              # "21st"
Number.ordinal(1, locale="fr")                  # "1er"

# English cardinal spelling (`en*` locales) with optional thresholds
Number.spell(102)                               # "one hundred and two"
Number.spell(10, after=10)                      # "10"
Number.spell(11, after=10)                      # "eleven"
```

### 4. Application Defaults & Async Request Scoping

Use `Number.use_locale()` and `Number.use_currency()` once during application bootstrap (e.g. inside `ServiceProvider.boot()`), and use the `ContextVar`-backed `Number.with_locale()` / `Number.with_currency()` context managers for per-request overrides in concurrent ASGI handlers or middleware:

```python
from swiftpy import Number

# Bootstrap defaults (process-wide)
Number.use_locale("de")
Number.use_currency("GBP")
Number.default_locale()                         # "de"
Number.default_currency()                       # "GBP"

# Per-request task-isolated override (safe across concurrent async tasks)
with Number.with_locale("fr"), Number.with_currency("EUR"):
    formatted = Number.currency(1000)           # "1 000,00 €"
# Reverts automatically to ("de", "GBP") on exit or exception
```

### `Number` Behavioral Contracts

| Method | Exact Python Behavioral Contract |
|---|---|
| `format()` / `currency()` | Accepts strictly `int`, `float`, and `Decimal` (`bool`, `None`, `complex`, `str`, and custom `__int__`/`__float__` objects raise `TypeError`; `NaN`/`Infinity` raise `ValueError`). Uses isolated `decimal.localcontext(DefaultContext)` with `ROUND_HALF_UP` (never mutating or breaking under caller `decimal` settings/traps). Normalizes `-0` / `-0.00` to positive zero. Currency parameter is `in_` (avoiding Python's `in` keyword); emits standard ASCII space `" "` in space-grouped or space-separated outputs. |
| `abbreviate()` / `for_humans()` / `file_size()` | Scales via exact `Decimal` division and rounds with `ROUND_HALF_UP`, promoting tiers automatically when rounding reaches the next unit boundary (`1499` → `"1K"`, `1500` → `"2K"`, `999_999` → `"1M"` / `"1 million"`, `1536` bytes → `"2 KB"` at `precision=0`, `1024**2 - 1` → `"1 MB"`). `file_size()` uses technical `"."` decimals (`B`–`YB`). |
| `parse()` / `parse_int()` | Accepts ASCII digits with optional leading `+`/`-`/`\u2212` and locale separators (including standard ASCII space, NBSP `\u00a0`, NNBSP `\u202f`, and Swiss `'`/`\u2019`). Rejects accounting parentheses `(1,000)`, non-ASCII Unicode digits, currency symbols (`$1,000.00`, `1.000,00 €`), and malformed strings with `ValueError`, and raises `TypeError` on non-`str`. `parse_int()` truncates toward zero via lossless `Decimal` before `int()` conversion. |
| `ordinal()` / `spell()` / `trim()` | `ordinal()` requires whole integers (`ValueError` on fractional floats/Decimals). `spell()` supports English (`en*`) up to `< 10^36` (`ValueError` on unsupported non-English locales). `trim()` returns `int` when `float.is_integer()`, preserves `float` otherwise, and strips trailing fractional zeros on `Decimal` without scientific-notation output (`Decimal("1200.00")` → `Decimal("1200")`). |
| `use_locale()` / `with_locale()` | Resolution precedence: explicit argument > active `ContextVar` (`with_locale` / `with_currency`) > bootstrap default (`use_locale` / `use_currency`) > `"en"` / `"USD"`. Changing locale leaves currency unchanged and vice versa; `ContextVar` overrides isolate safely across both concurrent `asyncio` tasks and worker threads, and `Number` never calls OS `locale.setlocale()`. Locale tags must be BCP-47/underscore identifiers without POSIX encoding suffixes (e.g. pass `"de_DE"`, not `"de_DE.UTF-8"`). |

---

## Path, URL & Redirect Helpers

### 1. Project Path Helpers (`base_path`, `app_path`, `config_path`, `database_path`, `storage_path`)

Each path helper resolves relative to the active `Application.project_root` (when configured) or falls back to `Path.cwd()`, returning a `pathlib.Path` without performing disk I/O and validating child paths against traversal (`../`, `%2e%2e/`, null bytes, Windows drive prefixes) via `PathNormalizer` (lexical normalization only; use `PathNormalizer.resolve_safe_path()` before opening user-influenced paths that may traverse symlinks on disk):

```python
from swiftpy import app_path, base_path, config_path, database_path, storage_path

root = base_path()
env_file = base_path(".env")
controller = app_path("http/controllers/user_controller.py")
app_cfg = config_path("app.py")
seeder = database_path("seeders/database_seeder.py")
log_file = storage_path("logs/swiftpy.log")
```

### 2. Asset, Secure URL, Reverse Action & Redirect Helpers

Configure `APP_URL` (`app.url`) and optional `ASSET_URL` (`app.asset_url`) in `.env` / `config/app.py`. SwiftPY builds absolute URLs from `app.asset_url` (assets only), `app.url`, or the ASGI server address—**never** from untrusted client `Host` headers:

```python
from app.http.controllers.user_controller import UserController
from swiftpy import action, asset, redirect, secure_asset, secure_url, to_action

# Static asset URLs (honors ASSET_URL when set)
logo_url = asset("img/photo.jpg")
cdn_css = secure_asset("css/app.css")

# Explicit HTTPS URLs with extra path segments
profile_url = secure_url("user/profile", [1])

# Reverse route lookup by handler or (Controller, method_name)
users_url = action(UserController.index)
user_url = action((UserController, "show"), {"user_id": 1})

# HTTP redirect responses (allowed statuses: 301, 302, 303, 307, 308)
home_resp = redirect("/home")
action_resp = to_action(
    (UserController, "show"),
    {"user_id": 1},
    status=302,
    headers={"X-Framework": "SwiftPY"},
)
```

> **Security note:** Never pass unvalidated user input directly to `redirect()`. Validate redirect destinations against an explicit allowlist before redirecting.

---

## Flow Control, Retries & Task-Scoped Memoization

### 1. Conditional Aborts & Exceptions (`abort_if`, `abort_unless`, `throw_if`, `throw_unless`)

```python
from swiftpy import abort_if, abort_unless, throw_if, throw_unless
from swiftpy.core.exceptions import ForbiddenError

abort_if(account_locked, 403, "Account locked")
abort_unless(is_admin, 403, "Admins only", headers={"X-Policy": "rbac"})

# Raise an Exception class (with args), Exception instance, or RuntimeError message;
# otherwise returns the evaluated condition value unchanged.
throw_if(balance < 0, ValueError, "Balance cannot be negative")
current_user = throw_unless(maybe_user, ForbiddenError, "Not allowed")
```

### 2. Non-Blocking Retries (`retry`)

`retry()` is `async` and uses `asyncio.sleep()` with durations in **seconds** (`float`). An integer `times` specifies the maximum **total** number of attempts (not extra retries). It accepts sync or async callbacks (with 0 args or 1 `attempt` arg), fixed delays, sleep schedules (`[0.1, 0.2]`), synchronous callable backoff `(attempt, exc) -> float`, and an optional synchronous `when(exc)` predicate:

```python
from swiftpy import retry

data = await retry(
    5,
    lambda attempt: fetch_remote_item(attempt),
    sleep=0.1,
    when=lambda exc: isinstance(exc, TimeoutError),
)

# Or supply an explicit per-retry sleep schedule in seconds:
result = await retry([0.1, 0.2], sync_or_async_operation)
```

### 3. Per-Request / Per-Task Memoization (`@once`)

Decorate synchronous zero-argument functions, `self`-only methods, or `@classmethod` (`cls`-only) methods with `@once` to memoize their result inside SwiftPY's `Context` (isolated per async task, backed by weak references for weak-referenceable instances, bounded to 10,000 entries, and cleared automatically at the end of every HTTP request; exceptions are not cached). Inside long-lived WebSocket message loops or CLI scripts, call `Context.clear()` explicitly when starting a new logical unit of work:

```python
import secrets
from swiftpy import once

@once
def request_nonce() -> str:
    return secrets.token_hex(8)

class NumberService:
    @once
    def all(self) -> list[int]:
        return [1, 2, 3]
```

---

## Value, Object, Date & Request Helpers

```python
from swiftpy import atap, blank, filled, literal, now, request, tap, today

# Blank / filled checks (0, 0.0, False are NOT blank; None, whitespace, empty containers ARE blank)
blank("")          # True
blank("   ")       # True
blank(0)           # False
blank(False)       # False
filled("SwiftPY")  # True

# Dynamic attribute namespace (compatible with isset())
obj = literal(name="Joe", languages=["Python", "SQL"])
obj.name           # "Joe"

# Fluent side-effect chaining (use atap() for async callbacks / ORM save/update;
# prefer the callback form tap(obj, lambda o: ...) when strict static checking of
# method names and arguments is required, as the dynamic proxy accepts any attribute)
updated = tap(profile, lambda p: p.mark_seen())
chained = tap(items).append("next")
saved_user = await atap(user).save()

# Timezone-aware datetimes: now() and start-of-day today() (resolves explicit tz -> app.timezone -> UTC; never OS local tz)
current = now()
midnight = today("America/New_York")

# Active request & container shortcuts inside request handling
# (JSON and form-urlencoded bodies preload automatically; call await request().input() for multipart/chunked bodies)
req = request()
page = request("page", "1")
```

---

## Debugging & Encryption Helpers

### 1. Bounded Debug Output (`dump`, `dd`)

`dump(*values)` formats values via a character-bounded `pprint.PrettyPrinter(..., depth=8, sort_dicts=False)` stream to `sys.stderr` (truncating at 64 KiB without allocating unbounded intermediate strings, redacting `Config` objects and ORM `__hidden__` fields, and silenced when `app.env` is `"production"`/`"prod"`/`"staging"` with `app.debug` false). `dd(*values)` dumps and raises `DumpAndDie(HttpException)` (`500`), halting the handler without killing the ASGI worker process or putting dumped data in HTTP responses:

```python
from swiftpy import dd, dump

dump(payload, headers)
dd(payload)  # dumps to stderr, then raises DumpAndDie
```

### 2. Authenticated Encryption (`encrypt`, `decrypt`)

`encrypt()` and `decrypt()` provide AES-256-GCM authenticated encryption using a 32-byte key derived from `APP_KEY` via HKDF-SHA256, JSON serialization by default (never `pickle`), unique random 96-bit nonces, and seamless rotation across `app.previous_keys` (`APP_PREVIOUS_KEYS`):

```python
from swiftpy import DecryptException, decrypt, encrypt

token = encrypt({"user_id": 42, "scope": "export"})
payload = decrypt(token)

# Raw unserialized string mode
raw_token = encrypt("secret-text", serialize=False)
raw_text = decrypt(raw_token, serialize=False)
```

Invalid, tampered, truncated, cross-mode (`serialize=False` decrypted with `serialize=True` or vice versa), or wrong-key tokens raise `DecryptException` with a constant generic error message.

---

## Additional Support Helpers

- **`isset(data, *keys)`** ([Application & Config Guide](2026-11-15-core-application-di-and-config.md#helper-functions-isset-env-config-)): Checks whether every key/dot-path exists and is not `None` across dicts, sequences, sets, `Request`, `FormData`, `FormRequest`, `ValidatedData`, `Config`, `Model`, `BaseSchema`, `SimpleNamespace`, and dataclasses.
- **`snake_case(name)` / `pluralize(word)`**: Zero-dependency acronym-aware string inflection used by ORM table naming and CLI scaffolding (`APIKey` -> `api_key` -> `api_keys`).
- **`Hash` & Async Password Helpers** ([Authentication & Security Guide](2026-11-15-authentication-and-security.md)): `Hash.make()`, `Hash.check()`, `await Hash.make_async()`, `await Hash.check_async()`, and `Hash.needs_rehash()`.

---

## Important Defaults & Production Safeguards

1. **Mutation vs. Copy-on-Write:** Only `Arr.set()`, `Arr.forget()`, `Arr.pull()`, and `Arr.push()` mutate inputs in place. All other `Arr` helpers return new containers (`Arr.except_()` uses copy-on-write path cloning so caller nested dicts/lists remain untouched).
2. **Synchronous Callbacks Only:** All callback-taking `Arr` methods, `@once`, `tap()`, and `retry()`'s `when`/`sleep` callbacks reject `async def` coroutine functions / awaitables with `TypeError` rather than evaluating unawaited coroutine objects as truthy; use `atap()` for async callbacks or async ORM methods.
3. **Private-Attribute & Lazy-Load Protection:** When `Arr.pluck()` or `Arr.select()` inspects `Model`, `BaseSchema`, or Python object instances, `_`-prefixed and dunder attributes raise `ValueError`, and unloaded ORM relationships return `None` / omitted without triggering `LazyLoadingDisabledError`.
4. **Cycle & Memory Guards:** `Arr.flatten()` and `Arr.query()` detect circular container references and raise `ValueError`. `Arr.take()` uses `itertools.islice` and bounded `collections.deque` so lazy iterators do not allocate unbounded memory. `dump()` caps depth (`8`) and output (`64 KiB`), and `encrypt()`/`decrypt()` cap payload size (`1 MiB`).
5. **Non-Cryptographic Randomness:** `Arr.random()` and `Arr.shuffle()` use Python's `random` PRNG (and an isolated `random.Random(seed)` when `seed` is provided so concurrent ASGI tasks never share seed state). Use `encrypt()`/`decrypt()` for authenticated secrets and Python's `secrets` module for random tokens.
6. **Concurrency-Safe Number Localization & Strict Bounds:** Never call `Number.use_locale()` or `Number.use_currency()` per request on concurrent ASGI workers; use `with Number.with_locale(...):` / `with Number.with_currency(...):` instead. `Number` rejects `bool`, `NaN`, and `Infinity`/`-Infinity` across all numeric inputs and caps precision (`<= 100`), exponents (`abs(exp) <= 1000`), raw locale tag length (`<= 64`), raw currency code length (`<= 16`), and raw parsed string length (`<= 1000`).
7. **Origin Trust & Open Redirects:** `asset()`, `secure_asset()`, `secure_url()`, and `action()` never read client-controlled `Host` headers; set `APP_URL` (and `ASSET_URL` if serving from a CDN) in `.env`, and always allowlist user-supplied redirect destinations before calling `redirect()`.

---

## Next Step

Continue to [Core Kernel, Lifecycle, Config & DI Container](2026-11-15-core-application-di-and-config.md) or [Active Record ORM & Relationships](2026-11-15-orm-models-and-relationships.md) to apply these helpers alongside `ModelCollection`, `Request`, and `Config`.
