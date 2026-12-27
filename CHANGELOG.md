# Changelog

All notable changes to SwiftPY will be documented in this file.

## [Unreleased]

## [0.5.4] - 2026-12-27

### Added
- **Reverse Slug Helper (`swiftpy/support/_str_ops.py`, `swiftpy/support/strings.py`, `swiftpy/support/stringable.py`):**
  - Added `Str.unslug(slug, separator="-", *, style="title")` and fluent `Stringable.unslug(...)` to convert delimited slugs back into title-cased (`style="title"`) or APA-cased (`style="apa"`) strings in a single linear split pass while dropping empty separator segments and validating arguments strictly.
- **Application-Focused `AGENTS.md` Scaffolding (`swiftpy/console/stubs/project/AGENTS.md.stub`, `swiftpy/console/stubs/__init__.py`, `swiftpy/console/commands/new.py`):**
  - Added `get_project_stub()` and shipped a dedicated application-developer `AGENTS.md` via `swiftpy new` (distinct from the framework contributor `AGENTS.md`), covering the project layout, all `make:*` generators, DI/context isolation, async rules, ORM/migrations, security, and verification gates.
  - Added `tests/support/test_str_core.py`, `tests/support/test_stringable.py`, `tests/typing/test_v054_unslug_typing.py`, and CLI/AST/import accuracy tests in `tests/console/test_new_command.py` and `tests/console/test_stubs_and_make.py`.

### Changed
- `swiftpy new --force` preserves any existing user-customized `AGENTS.md` and prints a preservation notice rather than overwriting it; generated project `README.md` now references `AGENTS.md`.
- Bumped `swiftpy-framework` package version (`pyproject.toml`), `swiftpy new` & `swiftpy package` dependency floors (`>=0.5.4`), `.github/workflows/ci.yml` wheel smoke checks, documentation references, and `uv.lock` to `0.5.4`.

### Security
- Added a time-bounded (`2027-01-15`) and AST reachability-guarded `pip-audit` waiver for upstream `CVE-2026-137940` in `pillow==13.0.0` (`PIL.ImageMath` integer-overflow DoS, fixed in unreleased Pillow `13.1.0`). Verified via `test_cve_2026_137940_pillow_imagemath_not_used_in_swiftpy` that `swiftpy/` never imports or calls `PIL.ImageMath`.

## [0.5.3] - 2026-12-13

### Added
- **Fluent Exception Handling Pipeline (`swiftpy/core/exceptions.py`, `swiftpy/core/application.py`, `swiftpy/http/exceptions.py`):**
  - Added `Application.with_exceptions(callback)` configuring the container-bound `ExceptionHandler` fluently (`report()`, `ReportableHandler.stop()` / `return False`, `context()`, `dont_report_duplicates()` using `WeakSet` with bounded `OrderedDict` fallback for `__slots__` exceptions, `level()`, `dont_report()`, `dont_report_when()`, `stop_ignoring()`, `render()`, `should_render_json_when()`, `respond()`, and `throttle()`).
  - Added `ShouldntReport` mixin alongside updated `_internal_dont_report` defaults (ignoring routine `NotFoundError`, `ModelNotFoundError`, `RecordNotFoundError`, `UnauthorizedError`, `AuthenticationError`, `ForbiddenError`, `MethodNotAllowedError`, `ValidationError`, `ValidationException`, `FileValidationError`, `TooManyRequestsError`, `DumpAndDie`, and `ClientDisconnect`, while preserving `BadRequestError` and `5xx` reporting).
  - Added DI-enabled `exc.report()`, `exc.render()`, and `exc.context()` exception methods plus sync/async `report(exc)` / `await areport(exc)` helpers (with event-loop background task tracking drained cleanly on `Application.shutdown()`).
  - Moved `BadRequestError`, `UnauthorizedError`, `ForbiddenError`, `NotFoundError`, `MethodNotAllowedError`, `ValidationError`, and `InternalServerError` to `swiftpy/http/exceptions.py` (breaking the `router.py -> core/exceptions.py` import cycle while preserving full re-exports from `swiftpy.core.exceptions`), updated `abort()` to raise typed subclasses, and updated `Application._dispatch_http()` to raise `NotFoundError()`.
- **Built-In HTML Error Pages & Publishing (`swiftpy/core/_error_pages.py`, `swiftpy/views/templates/errors/`):**
  - Added 10 built-in HTML error templates (`401`, `402`, `403`, `404`, `419`, `429`, `500`, `503`, `4xx`, `5xx`), debug-mode HTML diagnostics, custom template lookup (`views/errors/` then `resources/views/errors/`), production `>= 500` message masking, and `swiftpy vendor:publish --tag=swiftpy-errors` registration in `FrameworkServiceProvider.boot()`.
- **Probabilistic `Lottery`, `Limit` Descriptors & `Request` Content Negotiation (`swiftpy/support/lottery.py`, `swiftpy/cache/rate_limiter.py`, `swiftpy/http/request.py`):**
  - Added CSPRNG-backed `Lottery`, `LotteryFake` (`always_win()`, `always_lose()`, `fix()`, `force_result_with()`, `determine_results_normally()`, `.winner()`, `.loser()`, `.choose()`, callable invocation) isolated via `ContextVar`.
  - Added `Limit` (`per_second`, `per_minute`, `per_minutes`, `per_hour`, `per_hours`, `per_day`, `per_days`, `none`, `.by()`) and `Unlimited` descriptors integrated with `ExceptionHandler.throttle()` and `RateLimiter`.
  - Added `Request.is_()`, `is_json()`, `ajax()`, `wants_json()`, `accepts_any_content_type()`, `expects_json()`, and `prefers_html()` with RFC 9110 `Accept` quality/specificity parsing driving API-first JSON vs. HTML error negotiation.
- **Exports, CI, Tests & Documentation:**
  - Exported `Limit`, `Lottery`, `LotteryFake`, `ReportableHandler`, `ShouldntReport`, `Unlimited`, `areport`, and `report` across `swiftpy`, `swiftpy.core.exceptions`, `swiftpy.http.exceptions`, `swiftpy.cache`, `swiftpy.support`, and `swiftpy.helpers`.
  - Added `tests/core/test_error_handling_v053.py`, `tests/support/test_lottery.py`, `tests/cache/test_limit.py`, `tests/http/test_request_negotiation.py`, and `tests/typing/test_v053_error_handling_typing.py`.

### Changed
- **Browser HTML Error Negotiation:** Requests that explicitly prefer HTML (such as browsers sending `Accept: text/html, ...` without preferring JSON) now receive rendered HTML error pages instead of JSON by default; API clients (`Accept: application/json`, `*/*`, missing `Accept`, or `X-Requested-With: XMLHttpRequest`) continue to receive JSON. Strictly JSON-only applications can force JSON unconditionally for all clients via `app.with_exceptions(lambda e: e.should_render_json_when(lambda _req, _exc: True))`.
- Cleaned internal development annotations, leftover punctuation artifacts, and external framework comparison references across `swiftpy/` source modules and updated error-handling, request/response, routing, rate-limiting, helper, quick-start, and release documentation.
- Bumped `swiftpy-framework` package version (`pyproject.toml`), `swiftpy new` & `swiftpy package` dependency floors (`>=0.5.3`), and `uv.lock` to `0.5.3`.

## [0.5.2] - 2026-12-09

### Changed
- **Out-of-the-Box Image Manipulation Support (`pyproject.toml`, `swiftpy/console/commands/new.py`, `swiftpy/images/`):**
  - Promoted `pillow>=11.3.0` from an optional extra into `swiftpy-framework`'s core `[project].dependencies` (removing the duplicate entry from `[dependency-groups].dev`), so fluent image manipulation (`Image`, `request.image()`, `Storage.image()`) works out of the box for both minimal apps and scaffolded projects without a separate `pip install "swiftpy-framework[images]"` step.
  - Updated `swiftpy new` (`_get_pyproject_toml` and `ENV_EXAMPLE_CONTENT`) and root `.env.example` to scaffold `"swiftpy-framework>=0.5.2"` and `"pillow>=11.3.0"` directly alongside `config/images.py`, and updated `swiftpy package` to target `"swiftpy-framework>=0.5.2"`.
  - Preserved `[project.optional-dependencies].images = ["pillow>=11.3.0"]` as a backward-compatible alias and preserved `ImageDependencyError` with updated remediation guidance (`swiftpy-framework>=0.5.2` / `pillow>=11.3.0`) for stripped or pre-v0.4.8 environments.
- **CI, Tests & Documentation:**
  - Updated `.github/workflows/ci.yml` wheel smoke verification to assert real `Image` WebP encoding directly on the base `dist/*.whl` wheel (while keeping a backward-compatibility install check for `dist/*.whl[images]`).
  - Updated `tests/images/test_storage_and_lifecycle.py`, `tests/console/test_new_command.py`, `tests/console/test_phase9_cli_remediation.py`, `tests/packages/test_package_scaffold.py`, [Fluent Image Manipulation](documentations/2026-11-15-images.md), [Installation & Quick Start](documentations/2026-11-14-installation-quick-start.md), [Filesystem Storage, Uploads & Mail](documentations/2026-11-15-filesystem-storage-and-mail.md), [HTTP Requests & Responses](documentations/2026-11-20-request-and-responses.md), [README.md](README.md), and `uv.lock` for `0.5.2`.

## [0.5.1] - 2026-12-08

### Added
- **String & Fluent String Helpers (`swiftpy/support/strings.py`, `stringable.py`, `html.py`, `_str_ops.py`, `_markdown.py`, `_inflector.py`, `_transliterate.py`):**
  - Added stateless `Str` facade implementing all 91 Section-1 string methods (`after`, `after_last`, `apa`, `ascii`, `before`, `before_last`, `between`, `between_first`, `camel`, `char_at`, `chop_end`, `chop_start`, `contains`, `contains_all`, `counted`, `deduplicate`, `doesnt_contain`, `doesnt_end_with`, `doesnt_start_with`, `ends_with`, `excerpt`, `finish`, `from_base64`, `headline`, `initials`, `inline_markdown`, `is_`, `is_ascii`, `is_json`, `is_match`, `is_ulid`, `is_url`, `is_uuid`, `kebab`, `lcfirst`, `length`, `limit`, `lower`, `ltrim`, `markdown`, `mask`, `match`, `match_all`, `ordered_uuid`, `pad_both`, `pad_left`, `pad_right`, `password`, `plural`, `plural_studly`, `position`, `random`, `remove`, `repeat`, `replace`, `replace_array`, `replace_end`, `replace_first`, `replace_last`, `replace_matches`, `replace_start`, `reverse`, `rtrim`, `singular`, `slug`, `snake`, `squish`, `start`, `starts_with`, `studly`, `substr`, `substr_count`, `substr_replace`, `swap`, `take`, `title`, `to_base64`, `transliterate`, `trim`, `ucfirst`, `ucsplit`, `ucwords`, `ulid`, `unwrap`, `upper`, `uuid`, `uuid7`, `word_count`, `word_wrap`, `words`, `wrap`) plus `Str.of()`.
  - Added immutable fluent `Stringable` value object (`Str.of()`, `string()`) implementing all 120 fluent, terminal, `basename`/`dirname`/`class_basename`, `explode`/`split`, `scan` (`sscanf`), `strip_tags`, `pipe`/`tap`, AES-256-GCM `encrypt`/`decrypt`, `hash`, `to_html_string`, `to_uri`, and 16 `when*` conditional combinators.
  - Added pure-Python linear-time GitHub-Flavored Markdown renderer (`markdown`, `inline_markdown`) with secure XSS defaults (`html_input="strip"`, `allow_unsafe_links=False`), zero-dependency Unicode transliteration and invisible-whitespace trimming, enhanced bidirectional English inflector preserving 100% ORM compatibility (`singularize()`), CSPRNG `random()`/`password()`/`uuid()`/`ordered_uuid()`/`uuid7()`/`ulid()`, `ContextVar`-isolated `fake_random_strings()`/`fake_uuids()`/`fake_ulids()` alongside `create_*_using()`/`normally()` hooks, `HtmlString` (integrated with `ViewEngine` & `MailTemplateRenderer`) & `e(double_encode=...)`, `class_basename()`, `re_replace_array()`, and `string()` (preserving `swiftpy.str_` as `swiftpy.validation.str_`).
- **Translation Pluralization (`swiftpy/translation/translator.py`, `swiftpy/translation/__init__.py`):**
  - Added `Translator.choice()` / async `Translator.achoice()` with pipe & numeric-interval (`{n}`, `[a,b]`, `]a,b[`, `*`) selection, `Sized` collection counts, automatic `:count` substitution, `trans_choice()`, `atrans_choice()`, and `__()` alias.
- **Exports, Tests, CI & Documentation:**
  - Exported all new symbols across `swiftpy.support`, `swiftpy.translation`, `swiftpy.helpers`, and lazy top-level `swiftpy`.
  - Added `tests/support/test_str_core.py`, `tests/support/test_str_identifiers_and_markdown.py`, `tests/support/test_stringable.py`, `tests/typing/test_v051_strings_typing.py`, expanded `tests/support/test_strings.py`, `tests/translation/test_translator.py`, `tests/views/test_views.py`, `tests/core/test_helpers.py`, updated `.github/workflows/ci.yml` Pyrefly/wheel-smoke contracts, and authored [Strings & Fluent Strings Guide](documentations/2026-11-15-strings-and-fluent-strings.md).

### Changed
- Bumped `swiftpy-framework` package version (`pyproject.toml`), `swiftpy new` & `swiftpy package` dependency floors, `tests/console/test_phase9_cli_remediation.py`, [Documentation Plan](docs/2026-11-14_documentation_plan.md), [Helpers & Support Utilities](documentations/2026-11-15-helpers-and-support-utilities.md), [Package Development](documentations/2026-11-15-package-development.md), [Installation & Quick Start](documentations/2026-11-14-installation-quick-start.md), [README.md](README.md), and `uv.lock` to `0.5.1`.

## [0.5.0] - 2026-12-08

### Added
- **Cache-Backed Rate Limiter Subsystem (`swiftpy/cache/rate_limiter.py`, `swiftpy/helpers/helper.py`):**
  - Added container-scoped `RateLimiterManager` singleton (registered in `FrameworkServiceProvider.register()`), static async `RateLimiter` facade, and `rate_limiter(store=None)` helper with dedicated `"rate_limiter:"` default key namespacing (`cache.limiter_prefix`) preventing key collisions with application cache entries.
  - Added `attempt()` (4 overlap-free overloads supporting sync and async callbacks, `None -> True`, value preservation for falsy `0`/`""`/`[]`, custom `decay_seconds`, and fail-closed count retention on exception), `too_many_attempts()`, `increment(decay_seconds=60, amount=1)` / `hit()`, clamped `decrement()`, `attempts()`, `remaining()` / `retries_left()`, `available_in()`, `clear()` / `reset_attempts()`, and `.store()` store switching.
  - Added `ContextVar`-isolated `RateLimiter.fake()` / `RateLimiterFake` test double with deterministic clock advancement (`advance()` / `travel()`), per-store in-memory isolation, nested token restoration, and sync/async context manager support.
  - Added automatic `_acquire_key_lock` + `<key>:timer` fallback for custom `CacheDriver` subclasses that do not implement native TTL inspection.
- **Cache Driver TTL & Atomic Primitives (`swiftpy/cache/driver.py`, `swiftpy/cache/drivers/`, `swiftpy/cache/cache.py`):**
  - Added non-breaking `async def ttl(key) -> float | None` across `CacheDriver`, `MemoryDriver`, `RedisDriver` (`PTTL`), and `Cache`.
  - Added atomic conditional increment (`_INCR_IF_BELOW_LUA` on Redis, `asyncio.Lock` on `MemoryDriver`) and non-negative clamped decrement (`_CLAMPED_DECR_LUA` on Redis, `asyncio.Lock` on `MemoryDriver`) eliminating TOCTOU overshoots under concurrent load.
- **Configuration, Diagnostics, Exports, Tests, CI & Documentation:**
  - Added additive `"limiter": env("CACHE_LIMITER") or None` in `config/cache.py` and `swiftpy new`, `CACHE_LIMITER=` in `.env.example`, and `"Rate Limiter"` under `Drivers` in `swiftpy about`.
  - Lazily exported `RateLimiter`, `RateLimiterFake`, `RateLimiterManager`, and `rate_limiter` from top-level `swiftpy`, `swiftpy.cache`, and `swiftpy.helpers`.
  - Added `tests/cache/test_rate_limiter.py`, `tests/cache/test_rate_limiter_redis.py`, `tests/cache/test_rate_limiter_concurrency.py`, `tests/typing/test_v050_rate_limiter_typing.py`, expanded `test_memory_cache.py`, `test_driver_correctness.py`, `test_helpers.py`, `test_new_command.py`, updated `.github/workflows/ci.yml` Pyrefly/wheel-smoke contracts, and authored [Rate Limiting Guide](documentations/2026-11-15-rate-limiting.md).

### Changed
- Bumped `swiftpy-framework` package version (`pyproject.toml`), `swiftpy new` & `swiftpy package` dependency floors, `tests/console/test_phase9_cli_remediation.py`, [Documentation Plan](docs/2026-11-14_documentation_plan.md), [Cache, Events & Background Queues](documentations/2026-11-15-cache-events-and-queues.md), [Installation & Quick Start](documentations/2026-11-14-installation-quick-start.md), [README.md](README.md), and `uv.lock` to `0.5.0`.

## [0.4.9] - 2026-12-07

### Added
- **Package Discovery & Manifest Caching (`swiftpy/core/packages.py`, `swiftpy/core/application.py`):**
  - Added PEP 621 entry-point discovery for `swiftpy.providers` and `swiftpy.aliases` via `importlib.metadata.entry_points()`, `[tool.swiftpy] dont-discover` opt-out (`"*"` wildcard + normalized PEP 503 package name matching), `config/app.py` (`dont_discover`, `auto_discover_packages`), and `Application(..., auto_discover_packages=..., dont_discover=..., running_in_console=...)`.
  - Added atomic `bootstrap/cache/packages.json` caching (`dump_manifest_cache()`, `clear_manifest_cache()`) with symlink/schema-version guards and corrupt/missing fallback to live discovery, container-bound `PackageRegistry`, `Application.discovered_packages`, `Application.aliases` & typed `Application.resolve_alias()`, and deterministic boot ordering (`FrameworkServiceProvider` -> discovered package providers -> `app/providers` -> app `register`/`boot`).
- **Service Provider Resource Helpers (`swiftpy/core/providers/base.py`, `swiftpy/core/config.py`, `swiftpy/database/migrations/migrator.py`):**
  - Made `ServiceProvider.register()` a concrete no-op default with cycle-free `_bind_application()` and `self.app` property access.
  - Added `merge_config_from()` (deep & shallow merging preserving user overrides, `ContextVar` `.env` settings, and cached-config skip), `Config.is_cached` & callable/closure rejection in `Config.dump_cache()`.
  - Added `load_routes_from()` (skips when `app.routes_are_cached()`, supports `Router` instances, `register(router)` callables, and relative imports), `load_migrations_from()` + multi-directory `Migrator` support, `load_translations_from()` / `load_json_translations_from()`, `load_views_from()` (checks `<views_dir>/vendor/<ns>`, then `resources/views/vendor/<ns>`, then `<package_views>`), `load_view_components_as()`, `publishes()`, `publishes_migrations()`, `commands()`, `optimizes()`, and `reloads()`.
- **Localization Subsystem (`swiftpy/translation/`, `swiftpy/helpers/helper.py`, `swiftpy/helpers/paths.py`):**
  - Added JSON-only `Translator` supporting `lang/<locale>/<group>.json`, flat `lang/<locale>.json`, `lang/vendor/<ns>/<locale>/...` overrides, `fallback_locale`, nested dot keys, `:key`/`:Key`/`:KEY` placeholder capitalization, `ContextVar` copy-on-write `with_locale()`, startup `apreload()`, production zero-`stat` LRU caching (`auto_reload=False`), path-traversal/symlink guards, `trans()` / async `atrans()`, and traversal-safe `public_path()`, `resource_path()`, `lang_path()`, `views_path()`.
- **View Components (`swiftpy/views/components.py`, `swiftpy/views/engine.py`):**
  - Added `ViewComponent` base class, `ViewEngine.component()`, `ViewEngine.component_namespace()`, `ViewEngine.render_component()`, `ViewEngine.add_namespace(..., prepend=False)`, anonymous `components/*.html` rendering, and sandbox-safe Jinja2 `{{ component(...) }}` global.
- **Console Extension, Publishing, Lifecycle Hooks & Package Scaffolding (`swiftpy/console/`):**
  - Added `Command` ABC (`swiftpy/console/command.py`) and `bind_cli_app()` / `run_cli_command()` project discovery (`swiftpy/console/loader.py`), allowing package providers to register CLI commands discovered from `main.py` / `app`.
  - Added `swiftpy about` (`AboutCommand`, secret-free with `--only` / `--json`), `swiftpy vendor:publish` (`VendorPublishCommand` with `--provider`, `--tag`, `--force`, `--existing`, `--all`, containment/symlink/`.env` guards, and monotonic UTC migration timestamping), `swiftpy optimize` / `optimize:clear`, `swiftpy reload`, `swiftpy package:discover`, and `swiftpy package <name>` (`hatchling` + `src/<pkg>/` package generator, non-interactive flag-driven default with `-i`/`--interactive`).
- **Package Testing & Static Typing (`swiftpy/testing/package_test_case.py`):**
  - Added `PackageTestCase` with isolated `TemporaryDirectory` `project_root`, `get_package_providers()`, `define_environment()`, `define_routes()`, and async `run_command()` harness.
  - Exported all v0.4.9 public symbols lazily from top-level `swiftpy` (`AboutCommand`, `Command`, `DiscoveredPackage`, `PackageRegistry`, `PackageTestCase`, `TranslationError`, `Translator`, `ViewComponent`, `atrans`, `lang_path`, `public_path`, `resource_path`, `trans`, `views_path`, and `translation` submodule).

### Changed
- Bumped `swiftpy-framework` package version (`pyproject.toml`), `swiftpy new` dependency floor (`swiftpy/console/commands/new.py`), `tests/console/test_phase9_cli_remediation.py`, [Documentation Plan](docs/2026-11-14_documentation_plan.md), [README.md](README.md), and documentation guides to `0.4.9`.

## [0.4.8] - 2026-12-06

### Added
- **Fluent Image Manipulation Subsystem (`swiftpy/images/`, `config/images.py`, `swiftpy/http/request.py`, `swiftpy/filesystem/`):**
  - Added immutable, async-first `Image` class (`swiftpy.images` & lazy top-level `swiftpy`), `ImageManager` container-scoped singleton (`FrameworkServiceProvider.register()` + `config/images.py` & `swiftpy new`), `ImageDriver` protocol, `PillowImageDriver` (`[images]` optional extra `pillow>=11.3.0`), and isolated `ImageException` hierarchy (`ImageDependencyError`, `ImageSourceError`, `ImageDecodeError`, `ImageFormatError`, `ImageOperationError`, `ImageSecurityError`).
  - Added image creation from bytes (`from_bytes()`), raw/data-URI Base64 (`from_base64()`), local paths (`from_path()`), remote URLs (`from_url()` via SwiftPY's pooled `Http` client), multipart uploads (`from_upload()`, `await request.image(name)`, `image.file()`), and filesystem disks (`from_storage()`, `Storage.disk(...).image()`, `Storage.image()`).
  - Added ordered single-encode transformation pipelines (`resize`, `scale`, `cover`, `contain` with hex/CSS/`"transparent"`/`"dominant"`, `crop`, EXIF `orient`, clockwise `rotate`, `blur`, `grayscale`, `sharpen`, `flip_vertically`, `flip_horizontally`), conditional chaining (`when`, `unless`) + `Request.boolean()`, format conversion (`to_webp`, `to_jpg`, `to_jpeg`, `to_png`, `to_gif`, `to_avif`, `to_bmp`), quality clamping (`quality(1..100)`), `optimize()`, exports (`to_bytes`, `to_base64`, `to_data_uri`, `encode`, loop-safe `str(image)`), storage helpers (`store`, `store_as`, `store_publicly`, `store_publicly_as`), and processed metadata (`mime_type`, `extension`, `dimensions`, `width`, `height`, `dominant_color`).
  - Hardened with pre-decode `max_pixels` (`25_000_000`), `max_dimension` (`16_384`), `max_input_bytes` (`25 MiB`), and `64`-op pipeline caps, non-blocking SSRF private/loopback/metadata/redirect protection on `from_url()`, SVG rejection, EXIF GPS stripping, single-flight source byte loading, and `swiftpy.image` validation helper non-shadowing.
- **Exports, Typing, Tests, CI & Documentation:** Added `tests/images/` (5 test modules), `tests/typing/test_v048_images_typing.py`, expanded `tests/core/test_helpers.py`, `tests/console/test_new_command.py`, `tests/console/test_phase9_cli_remediation.py`, and `.github/workflows/ci.yml` Pyrefly/wheel-smoke contracts (`dist/*.whl` + `[images]` extra), authored [Fluent Image Manipulation Guide](documentations/2026-11-15-images.md), and updated request/storage/quickstart/plan/README docs.

### Changed
- Bumped `swiftpy-framework` package version (`pyproject.toml`), `swiftpy new` dependency floor (`swiftpy/console/commands/new.py`), `tests/console/test_phase9_cli_remediation.py`, [Installation & Quick Start](documentations/2026-11-14-installation-quick-start.md), [Documentation Plan](docs/2026-11-14_documentation_plan.md), [README.md](README.md), and `uv.lock` to `0.4.8`.

## [0.4.7] - 2026-12-06

### Added
- **Outbound HTTP Client (`swiftpy/http/client/`, `swiftpy/http/__init__.py`):**
  - Added the asynchronous `Http` facade, execution-cloned `PendingRequest` builder, `HttpRequest` immutable-header wrapper with credential redaction, and `HttpResponse` wrapper supporting `head`/`get`/`post`/`put`/`patch`/`delete`/`send()`, body/bytes/`json()` (with `Arr.get` dot notation)/`object()` (`SimpleNamespace`)/`collect()`/`resource()`, direct `res["key"]` indexing, `successful()`/`redirect()`/`failed()`/`client_error()`/`server_error()`, and all 16 HTTP status predicates (`ok()`, `created()`, `accepted()`, `no_content()`, `moved_permanently()`, `found()`, `bad_request()`, `unauthorized()`, `payment_required()`, `forbidden()`, `not_found()`, `request_timeout()`, `conflict()`, `unprocessable_entity()`, `too_many_requests()`, `server_error()`).
  - Added stdlib RFC 6570 URI template expansion (`with_url_parameters()`), prefix-preserving `base_url()`, `with_query_parameters()` + inline query merging, `as_json()` / `as_form()` / `as_multipart()`, `with_body()`, and `attach()` multipart file uploads (with `asyncio.to_thread()` disk-stream materialization and `aread()` buffering), case-insensitive `with_headers()` / `replace_headers()` / `accept()` / `accept_json()`, `with_basic_auth()`, `with_digest_auth()`, `with_token()`, `timeout()` (30s default) / `connect_timeout()` (10s default), and redacted `Http.dd()` / `Http.dump()`.
  - Added `retry()` with millisecond fixed/callable/schedule delays (`Sleep.fake()`-compatible), sync/async `when(exc, request)` in-place attempt mutation, and `throw=False`; added `on_error()` / `on_error_async()`, `throw()` / `throw_if()` / `throw_unless()` / `throw_if_status()` / `throw_unless_status()` / `throw_if_server_error()` / `throw_if_client_error()`, and configurable `RequestException` truncation (`truncate_at()`, `dont_truncate()`, `truncate_exceptions_at()`, `dont_truncate_exceptions()`, 120-char default).
  - Added container-scoped `HttpClientManager` (`FrameworkServiceProvider.register()` / `shutdown()`), additive `"client"` config defaults (`config/http.py` & `swiftpy new`), sync/async `global_request_middleware()` / `global_response_middleware()` / `with_middleware()`, allowlisted `global_options()` / `with_options()` (including `allow_redirects` and redacted `debug`), container-scoped `Http.macro()`, bounded concurrent `Http.pool()` & `Http.batch()` (`before`, `progress`, `then`, `catch`, `finally_`, `concurrency`, `BatchInProgressException`, and post-response `defer()` via `swiftpy.support.defer`), and `ContextVar`-isolated `Http.fake()` / `HttpFake` / `FakeSequence`.
- **Exports, Typing, Tests, CI & Documentation:** Lazily exported all 13 public HTTP client symbols (`BatchInProgressException`, `ConnectionException`, `FakeSequence`, `Http`, `HttpBatch`, `HttpClientException`, `HttpClientManager`, `HttpFake`, `HttpPool`, `HttpRequest`, `HttpResponse`, `PendingRequest`, `RequestException`) from top-level `swiftpy` and `swiftpy.http.client`; added `tests/http_client/` (9 test modules), `tests/typing/test_v047_http_client_typing.py`, expanded `tests/core/test_helpers.py` and `.github/workflows/ci.yml` Pyrefly/wheel-smoke contracts, added [Outbound HTTP Client Guide](documentations/2026-11-15-http-client.md), and updated testing/quickstart/plan documentation.

### Changed
- Bumped `swiftpy-framework` package version (`pyproject.toml`), `swiftpy new` dependency floor (`swiftpy/console/commands/new.py`), `tests/console/test_phase9_cli_remediation.py`, [Installation & Quick Start](documentations/2026-11-14-installation-quick-start.md), [Documentation Plan](docs/2026-11-14_documentation_plan.md), [README.md](README.md), and `uv.lock` to `0.4.7`.

## [0.4.6] - 2026-12-05

### Added
- **Value Transformation & Validator Helpers (`swiftpy/support/values.py`, `swiftpy/validation/validator.py`, `swiftpy/validation/__init__.py`):**
  - Added `transform(value, callback, default=None)` and async `atransform()` executing `callback(value)` when `filled(value)` is true, evaluating non-`type` callable defaults (0-arg or 1-arg), and rejecting awaitable results cleanly in synchronous `transform()`.
  - Added `validator(data, rules, messages=None, *, registry=None, stop_on_first_error=False) -> Validator` matching the 3-argument `(data, rules, messages)` order while rejecting un-awaited `Request` instances with a clear `TypeError` pointing to `await validate(request, rules)`.
- **HTML Views & Email Integration (`swiftpy/views/`, `swiftpy/core/application.py`, `swiftpy/mail/`):**
  - Added `ViewEngine`, `View`, `ViewError`, `ViewNotFoundError`, and `view()` supporting dot/slash template paths (`"auth.login"` -> `views/auth/login.html`), `namespace::template` package roots (`add_namespace()`), optional `[views]` extra (`jinja2.sandbox.SandboxedEnvironment` with `enable_async=True`, `auto_reload` tied to `app.debug`, production template caching, and `finalize` callable/object guards), fail-closed built-in fallback renderer (HTML/quote-escaping scalar substitution blocking control tags, private `_`/dunder access, and non-scalar values), off-loop path resolution (`asyncio.to_thread`), and traversal/symlink-escape protection.
  - Registered `ViewEngine` singleton in `FrameworkServiceProvider` bound to `Application.project_root` (plus optional `views.path`/`views.paths`), enabled direct `return view(...)` responses in `Application._wrap_handler()`, added optional `view: View | None = None` support to `MailMessage` / `Mailable` / `Mail` / `MailManager`, and added dot-notation template normalization to `MailTemplateRenderer.render()`.
- **Benchmarking, Deferred Callbacks, Async Sleep, Timebox & Uri (`swiftpy/support/benchmark.py`, `swiftpy/support/defer.py`, `swiftpy/support/sleep.py`, `swiftpy/support/timebox.py`, `swiftpy/support/uri.py`, `swiftpy/queue/worker.py`, `swiftpy/console/`):**
  - Added `Benchmark` (`measure`, `value`, `dd`, `measure_async`, `value_async`, `dd_async`) using `time.perf_counter_ns()`, bounded `iterations` (`<= 1_000_000`), and `support.debug.dd()` integration.
  - Added `defer(callback, *, name=None, always=False, timeout=None)`, `DeferredCallback`, and `deferred_scope(timeout=None)` using task-owned `Context` queues (`<= 1_000` entries), flushing strictly *after* HTTP response transmission in `Application.__call__` (and wrapping `QueueWorker.process_job`, `run_app_action`, and `SeedCommand._execute_seed`) while running only `.always()` callbacks on 4xx/5xx/exceptions/disconnects and propagating `asyncio.CancelledError`.
  - Added immutable async `Sleep` (`for_`, `and_`, `while_`, `then`, `until`, `sleep`, `usleep`, `microsecond(s)`..`day(s)`) backed by `asyncio.sleep()` (yielding on zero/faked `while_()` iterations) and cross-context-safe `ContextVar`-isolated `Sleep.fake()` / `SleepFake`.
  - Added async `Timebox` (`await Timebox().call(callback, microseconds=...)`, `.return_early()`, `.dont_return_early()`) with concurrency-safe per-invocation state and full delay enforcement on `Exception`.
  - Added immutable stdlib-backed `Uri` (`origin`, `scheme`, `authority`, `host`, `port`, `path`, `path_segments`, `query`, `query_params`, `fragment`, `with_query`, `with_query_if_missing`, `replace_query`, `push_onto_query`, `without_query`) with control-char/`1..65535` port/`32,768`-char length validation, early `parse_qsl(..., max_num_fields=...)` / encoding caps (`<= 1_000` params, depth `<= 8`), ignored empty keys, and conflict rejection on mixed scalar/nested keys.
- **Exports, Typing, Tests, CI & Documentation:** Re-exported all new symbols through `swiftpy.support`, `swiftpy.views`, `swiftpy.validation`, `swiftpy.helpers`, and lazy top-level `swiftpy`; added `tests/views/test_views.py`, `tests/validation/test_validator_helper.py`, `tests/support/test_benchmark.py`, `tests/support/test_defer.py`, `tests/support/test_sleep.py`, `tests/support/test_timebox.py`, `tests/support/test_uri.py`, `tests/typing/test_v046_helpers_typing.py`, expanded `tests/support/test_values.py`, `tests/mail/test_templates.py`, `tests/mail/test_mailable.py`, `tests/core/test_helpers.py`, `.github/workflows/ci.yml`, and developer docs (`documentations/`).

### Changed
- Bumped `swiftpy-framework` package version (`pyproject.toml`), `swiftpy new` dependency floor (`swiftpy/console/commands/new.py`), `tests/console/test_phase9_cli_remediation.py`, [Installation & Quick Start](documentations/2026-11-14-installation-quick-start.md), [Documentation Plan](docs/2026-11-14_documentation_plan.md), [README.md](README.md), and `uv.lock` to `0.4.6`.

## [0.4.5] - 2026-12-04

### Added
- **Path, URL, Redirect & Action Helpers (`swiftpy/helpers/paths.py`, `swiftpy/helpers/urls.py`, `swiftpy/helpers/helper.py`, `swiftpy/helpers/__init__.py`, `swiftpy/__init__.py`):**
  - **Application Path Helpers:** Added `base_path()`, `app_path()`, `config_path()`, `database_path()`, and `storage_path()` returning `pathlib.Path` relative to `Application.project_root` (or `Path.cwd()` fallback) without disk I/O and guarded against traversal via `PathNormalizer.normalize()`.
  - **URL, Reverse Action & Redirect Helpers:** Added `asset()`, `secure_asset()`, `secure_url()`, `action()`, `redirect()`, `to_action()`, and `UrlGenerationError`, honoring `app.asset_url` (`ASSET_URL`), `app.url` (`APP_URL`), and ASGI `scope["server"]` while ignoring untrusted `Host` headers, enforcing safe HTTP redirect statuses (`301`, `302`, `303`, `307`, `308`) and header/scheme validation, and supporting handler/decorator/controller reverse routing via `find_route_for_handler()`.
- **Flow Control, Value, Date, Request, Debug & Encryption Helpers (`swiftpy/http/exceptions.py`, `swiftpy/core/exceptions.py`, `swiftpy/support/flow.py`, `swiftpy/support/values.py`, `swiftpy/support/dates.py`, `swiftpy/support/debug.py`, `swiftpy/support/crypt.py`, `swiftpy/support/__init__.py`):**
  - **Flow Control:** Added `abort_if()` and `abort_unless()` (next to `abort()`), `throw_if()` and `throw_unless()`, async non-blocking `retry()` (seconds-based with fixed delays, schedules, dynamic callbacks, and `when` predicates), and task-isolated `@once` decorator backed by SwiftPY's `Context`.
  - **Values, Dates, Request & Container:** Added `blank()`, `filled()`, `literal()`, `tap()` / async `atap()` (including `.method()` chaining proxies), timezone-aware `now()` and midnight `today()` (`app.timezone` / `APP_TIMEZONE` -> `UTC` via `resolve_timezone()`), `request()` / `request(key, default)`, and additive `app(TargetType)` container resolution overload.
  - **Debug & Authenticated Encryption:** Added bounded `dump()` / `dd()` (`DumpAndDie(HttpException)` silenced in production with `debug=False`, never leaking dumped values into HTTP responses) and `encrypt()` / `decrypt()` (`DecryptException`) using AES-256-GCM with HKDF-SHA256 keys derived from `APP_KEY`, JSON serialization, 1 MiB payload caps, and `app.previous_keys` (`APP_PREVIOUS_KEYS`) rotation.
- **Static Typing, Tests, CI & Documentation:** Added `tests/core/test_path_helpers.py`, `tests/http/test_url_helpers.py`, `tests/http/test_abort_helpers.py`, `tests/support/test_values.py`, `tests/support/test_flow.py`, `tests/support/test_dates.py`, `tests/support/test_debug.py`, `tests/support/test_crypt.py`, `tests/typing/test_v045_helpers_typing.py`, expanded `tests/core/test_helpers.py`, updated `.github/workflows/ci.yml` Pyrefly paths and wheel-smoke contracts, and updated developer guides (`documentations/`).

### Changed
- Added optional `app.asset_url` (`ASSET_URL`) and `app.timezone` (`APP_TIMEZONE`) keys to `config/app.py`, `.env.example`, and the `swiftpy new` scaffold (`swiftpy/console/commands/new.py`).
- Bumped `swiftpy-framework` package version (`pyproject.toml`), `swiftpy new` dependency floor (`swiftpy/console/commands/new.py`), `tests/console/test_phase9_cli_remediation.py`, [Installation & Quick Start](documentations/2026-11-14-installation-quick-start.md), [Documentation Plan](docs/2026-11-14_documentation_plan.md), [README.md](README.md), and `uv.lock` to `0.4.5`.

## [0.4.4] - 2026-12-04

### Added
- **Number Formatting & Parsing Support Helpers (`swiftpy/support/number.py`, `swiftpy/support/__init__.py`, `swiftpy/helpers/helper.py`, `swiftpy/helpers/__init__.py`, `swiftpy/__init__.py`):**
  - Added the zero-dependency, stdlib-only `Number` utility facade exported from `swiftpy.support`, `swiftpy.helpers`, and lazily from top-level `swiftpy` (`_EXPORT_MAP` / `TYPE_CHECKING` / `__all__`).
  - **Pure-Python CLDR/ISO-4217 Formatting & Currency:** Added `Number.format()` (locale grouping including Indian `3,2` and Swiss `'` separators, `precision`/`max_precision` controls, and isolated `Decimal` `ROUND_HALF_UP` rounding), `Number.currency(number, in_=..., locale=..., precision=...)` (ISO-4217 minor-unit defaults, prefix/suffix spacing, negative-zero normalization), and overloaded `Number.trim()` (`int -> int`, `float -> int | float`, `Decimal -> Decimal` without scientific-notation output).
  - **Human Scaling, File Sizes, Ordinals, Parsing & Spelling:** Added `Number.abbreviate()` & `Number.for_humans()` (`K`/`thousand`..`Q`/`quadrillion` with rounding tier-promotion), `Number.file_size()` (1024-based `B`–`YB` with rounding tier-promotion), `Number.ordinal()` (`en`, `de`, `fr`, `es`, `it`, `pt`, `nl`, `sv`, `ja`/`zh`), strict `Number.parse()` & `Number.parse_int()` (supporting ASCII/NBSP/NNBSP/Swiss separators and Unicode minus while raising `ValueError` on malformed inputs and truncating `parse_int` via lossless `Decimal`), and English `Number.spell()` (with `after`/`until` thresholds and explicit `ValueError` on unsupported non-English locales).
  - **Defaults & Async Request Scoping:** Added `Number.default_locale()`, `Number.use_locale()`, `Number.default_currency()`, and `Number.use_currency()` alongside `ContextVar`-backed `Number.with_locale()` and `Number.with_currency()` context managers for task-isolated per-request overrides without mutating OS `locale.setlocale()`.
  - **Static Typing, Tests, CI & Documentation:** Added `tests/support/test_number.py` (including async task-isolation, cancellation cleanup, caller `decimal.getcontext` isolation, and DoS boundary suites), `tests/typing/test_v044_number_helpers_typing.py`, updated [Helpers & Support Utilities](documentations/2026-11-15-helpers-and-support-utilities.md), expanded CI Pyrefly & wheel-smoke `Number` contracts, and bumped `swiftpy-framework` to `0.4.4`.

### Changed
- Bumped `swiftpy-framework` package version (`pyproject.toml`), `swiftpy new` dependency floor (`swiftpy/console/commands/new.py`), `tests/console/test_phase9_cli_remediation.py`, [Installation & Quick Start](documentations/2026-11-14-installation-quick-start.md), [Core Kernel & Config](documentations/2026-11-15-core-application-di-and-config.md), [Documentation Plan](docs/2026-11-14_documentation_plan.md), [README.md](README.md), and `uv.lock` to `0.4.4`.

## [0.4.3] - 2026-12-03

### Added
- **Dictionary & List Support Helpers (`swiftpy/support/arr.py`, `swiftpy/support/__init__.py`, `swiftpy/helpers/helper.py`, `swiftpy/helpers/__init__.py`, `swiftpy/__init__.py`):**
  - Added the zero-dependency, stdlib-only `Arr` utility facade exported from `swiftpy.support`, `swiftpy.helpers`, and lazily from top-level `swiftpy` (`_EXPORT_MAP` / `TYPE_CHECKING` / `__all__`).
  - **Dot-Notation Access & Typed Guards:** Added `Arr.dict()` and `Arr.list()` (strictly typed dict/list dot-notation retrieval raising `TypeError` on wrong types or missing keys), `Arr.get()`, `Arr.exists()` (top-level only), `Arr.has()`, `Arr.has_all()`, and `Arr.has_any()` (preferring literal key matches before dot traversal and preserving explicit `None` values).
  - **In-Place Dot-Notation Mutators:** Added `Arr.set()`, `Arr.forget()` (deleting sibling list indices safely in descending order), `Arr.pull()`, and `Arr.push()` (creating missing intermediate dicts and leaf lists while refusing to clobber non-list leaves or scalar intermediates).
  - **Reshaping, Filtering & Projection:** Added non-mutating `Arr.collapse()` (list and dict modes), `Arr.cross_join()` (sequence and mapping modes), `Arr.divide()`, cycle-guarded `Arr.flatten(data, depth=None)`, `Arr.wrap()`, `Arr.only()`, copy-on-write `Arr.except_()`, `Arr.except_values(..., strict=...)`, type-narrowing `Arr.where_not_null()`, `Arr.pluck()` (with `*` wildcard and explicit segment-sequence support), and `Arr.select()` (including zero-import `Model`, `ModelCollection`, `BaseSchema`, `ValidatedData`, and dataclass inspection with private `_attr` rejection and lazy-load safety).
  - **Predicates, Transforms, Sorting, Sampling & Query Strings:** Added `Arr.every()`, `Arr.some()`, `Arr.first()`, `Arr.last()` (passing true forward index to 2-arg callbacks), `Arr.map()` (preserving dict keys and handling optional-2nd-param Python builtins like `int`, `str.strip`, `round`), `Arr.map_spread()`, `Arr.reject()`, `Arr.partition()`, stable `Arr.sort()` & `Arr.sort_desc()`, iterator-safe `Arr.take()`, isolated-PRNG `Arr.random()` & `Arr.shuffle()`, `Arr.join()`, and cycle-guarded RFC 3986 `Arr.query()`.
  - **Static Typing, Tests, CI & Documentation:** Added `tests/support/test_arr.py`, `tests/typing/test_v043_arr_helpers_typing.py` (`mypy --strict` + `pyrefly` `assert_type` verification), [Helpers & Support Utilities](documentations/2026-11-15-helpers-and-support-utilities.md), CI wheel-smoke `Arr` contracts, and bumped `swiftpy-framework` to `0.4.3`.

### Changed
- Bumped `swiftpy-framework` package version (`pyproject.toml`), `swiftpy new` dependency floor (`swiftpy/console/commands/new.py`), `tests/console/test_phase9_cli_remediation.py`, [Installation & Quick Start](documentations/2026-11-14-installation-quick-start.md), [Core Kernel & Config](documentations/2026-11-15-core-application-di-and-config.md), [Documentation Plan](docs/2026-11-14_documentation_plan.md), [README.md](README.md), and `uv.lock` to `0.4.3`.

## [0.4.2] - 2026-12-02

### Added
- **`ModelCollection[T]` & Visibility Helpers (`swiftpy/database/orm/collection.py`, `swiftpy/database/orm/relationships.py`, `swiftpy/database/orm/model.py`, `swiftpy/__init__.py`):**
  - Added `ModelCollection[T](list[T])` with `.contains()`, `.diff()`, `.except_()`, `.intersect()`, `.only()`, `.make_visible()`, `.make_hidden()`, `.unique()`, `.to_dict()`, `.copy()`, and collection-preserving slice indexing; updated `LoadedList[T]` to subclass `ModelCollection[T]` and updated `Model.all()`, `ModelQueryBuilder.get()`, and `RelationshipQueryBuilder.get()` return types to `ModelCollection[T]`.
  - Widened `Model.make_visible()` and `Model.make_hidden()` to accept variadic field names or sequences/collections, and exported `ModelCollection` and `Pivot` across `swiftpy.database.orm`, `swiftpy.database`, and top-level `swiftpy`.
- **Query Builder Grouping & Subquery Projections (`swiftpy/database/query_builder.py`):**
  - Added callable `where(callback)` / `or_where(callback)` parenthesis grouping across `QueryBuilder`, `ModelQueryBuilder`, `Model`, `Relation`, and `_BaseRelationshipQueryBuilder` (enforcing synchronous callbacks), plus `add_select()`, `_SelectSubquery`, internal `_table_alias`, and `_merge_where_group_from()`.
- **Constrained Relationships, `chaperone()`, `with_attributes()` & Persistence Helpers (`swiftpy/database/orm/relationships.py`, `swiftpy/database/orm/model.py`):**
  - Added copy-on-chain query modifiers (`.where()`, `.or_where()`, `.order_by()`, `.latest()`, `.oldest()`, `.in_random_order()`, `.limit()`, `.offset()`, `.take()`, `.skip()`, etc.) and `.with_attributes(attrs, as_conditions=True)` on `Relation`, preserving parent immutability and using PostgreSQL `ROW_NUMBER() OVER (PARTITION BY ...)` windowing when multi-parent eager loads set `.limit()`/`.offset()`.
  - Added `chaperone(relation_name=None)` on `HasMany`, `HasOne`, and `_BaseRelationshipQueryBuilder` with inverse-collision validation and cycle-safe `Model.to_dict()` serialization.
  - Added `Model.relation_query(name)` (resolving camelCase/snake_case relation configs directly while bypassing cached `_loaded_relations`), `Model.get_pivot()`, `Model.get_extra()`, non-mutating `Model.to_dict(visible=..., hidden=...)`, `save()` / `save_many()` on `_BaseRelationshipQueryBuilder`, hardened `create()` / `create_many()` (`BaseSchema` + `with_attributes` defaults inside `db.transaction()`), and `Model.refresh(with_relations=True)` reloading nested loaded relationships while cleaning stale aggregate/chaperone attributes.
- **Many-to-Many `Pivot` Helpers (`swiftpy/database/orm/relationships.py`):**
  - Added `Pivot` container and `BelongsToMany` methods `.with_pivot()`, `.as_()`, `.with_timestamps()`, `.order_by_pivot()`, and `.order_by_pivot_desc()` (also on `_BaseRelationshipQueryBuilder`), hydrating custom pivot columns/timestamps on both eager and lazy loads, automatically writing pivot timestamps in `attach()` and batched multi-row `sync()`, qualifying bare target columns against pivot-table ambiguity, and preserving backward compatibility for models with a literal `pivot` column unless `.as_("pivot")` is called explicitly.
- **Relationship Existence, Subquery Aggregates & Constrained Eager Loads (`swiftpy/database/orm/model.py`, `swiftpy/database/orm/relationships.py`):**
  - Propagated `Relation` modifiers and wrapped `where_has()`/`has()` callbacks in parenthesized groups inside `_apply_relation_existence()` (while stripping inner `ORDER BY`/`LIMIT`/`OFFSET`), and added `where_attached_to()`, `or_where_attached_to()`, `where_relation()`, and `or_where_relation()` on `ModelQueryBuilder`, `Model`, and `_BaseRelationshipQueryBuilder`.
  - Added `with_count()`, `with_exists()`, `with_sum()`, `with_avg()`, `with_min()`, and `with_max()` (supporting custom `" as alias"` names, callback filters, `.value()`/`.pluck()` projections, and self-referential table-alias + predicate rewriting) compiled via `_compiled_builder()`.
  - Widened `with_()` to parse `:col1,col2,...` projections (automatically retaining foreign/pivot join keys) and callback constraints via an `_EagerLoadNode` tree, and added `with_where_has()` (constraining both intermediate and leaf relations on dotted paths).

### Fixed
- **Auth Secret Filtering After `make_visible()` (`swiftpy/auth/auth_manager.py`, `swiftpy/auth/user_context.py`):** Stripped `__hidden__` and sensitive keys unconditionally when hydrating `AuthUser` / `Context` / JWT user payloads from `Model` instances so temporary `model.make_visible(...)` calls cannot leak credentials into authentication state.
- **ORM Refresh, `HasOne` Windowing, `BelongsToMany` Qualification, Batch `sync()`, Schema Defaults & Collection Hardening (`swiftpy/database/orm/model.py`, `swiftpy/database/orm/relationships.py`, `swiftpy/database/orm/collection.py`, `swiftpy/database/query_builder.py`, `swiftpy/database/pool.py`):**
  - Cleaned stale `_extra_attributes` and custom chaperone attributes out of `__dict__` in `Model.refresh()`, added recursive nested relation reloading, switched `Model.increment()` / `Model.decrement()` to `refresh(with_relations=False)`, deduplicated merged aggregates and deep-cloned `_SelectSubquery` in `_merge_constraints_from()`, and unwrapped redundant double parens in `_merge_where_group_from()`.
  - Enabled per-parent `ROW_NUMBER()` windowing (`limit=1` default) on multi-parent `HasOne.eager_load()`, applied `with_attributes()` defaults in `BelongsToMany.save()` and over unset `BaseSchema` defaults in `create()`, batched `BelongsToMany.sync()` via chunked `_insert_batch()`, blocked private/dunder attribute probing in `ModelCollection.contains()` / `unique()`, handled cloned-builder return values in `QueryBuilder.where_group()`, aligned `_BaseRelationshipQueryBuilder.__getitem__(slice) -> ModelCollection[T]`, and resolved remaining Pyrefly warnings in `pool.py` and `query_builder.py`.
- **Response Serialization of Temporary Visible Fields & Typing (`swiftpy/http/response.py`):** Prevented `_json_default()` from re-stripping `__hidden__` fields after `Model` / `ModelCollection.make_visible()` has already resolved visibility in `.to_dict()`, narrowed `ResponseHeaders.update()` through `_SupportsKeysAndGetItem` (`0` Pyrefly `[unsupported-operation]` errors), and widened `Response.__init__` content annotation (`bytes | bytearray | memoryview | str`) while avoiding redundant `bytes()` wrapping (`0` Pyrefly `[unnecessary-type-conversion]` warnings).
- **Multi-Parent Windowed Eager-Load Ordering (`swiftpy/database/orm/relationships.py`):** Preserved `ORDER BY` clauses when merging constraints into `ROW_NUMBER() OVER (PARTITION BY ...)` windowed eager loads across `HasMany`, `HasOne`, and `BelongsToMany`.

### Changed
- Bumped `swiftpy-framework` package version (`pyproject.toml`), `swiftpy new` dependency floor (`swiftpy/console/commands/new.py`), `tests/console/test_phase9_cli_remediation.py`, `.github/workflows/ci.yml` wheel-smoke typing contracts, `uv.lock`, [ORM Models & Relationships](documentations/2026-11-15-orm-models-and-relationships.md), [Database Query Builder & Migrations](documentations/2026-11-15-database-query-builder-and-migrations.md), [Installation & Quick Start](documentations/2026-11-14-installation-quick-start.md), and [README.md](README.md) to `0.4.2`.

## [0.4.1.post2] - 2026-12-02

### Added
- **File, Image & `sometimes` Validation Rules (`swiftpy/validation/rules/file.py`, `swiftpy/validation/rules/builtin.py`, `swiftpy/validation/rules/required.py`, `swiftpy/validation/rules/registry.py`, `swiftpy/validation/validator.py`, `swiftpy/__init__.py`):**
  - Added `file` (`FileRule`, `file()`, plus mapping Python class `UploadedFile` in rule lists, short-circuiting subsequent rules on failure), `image` (`ImageRule`, `image(allow_svg=False)`, with `image:allow_svg` opt-in for SVG header validation — not SVG XSS sanitization — and bounded container-header checks such as PNG `IHDR`+CRC32, WebP `RIFF`+`VP8`/`VP8L`/`VP8X` chunk validation, GIF LSD+block tag, and JPEG marker+segment-length checks while explicitly separating signature/header checks from full image decoding), `mimes` (`MimesRule`, `mimes(...)`), `mimetypes` (`MimeTypesRule`, `mimetypes(...)`), `extensions` (`ExtensionsRule`, `extensions(...)`), and `sometimes` (`SometimesRule`, `sometimes()`) rules to `swiftpy.validation` and top-level `swiftpy`.
  - Extended `MinRule`, `MaxRule`, and `BetweenRule` to validate `UploadedFile` sizes asynchronously via centralized `inspect_uploaded_file_size()` against actual stream content (`await file.get_real_size()`, with plain numbers in kilobytes = `1024` bytes such as `"nullable|image|mimes:jpg,jpeg,png,gif|max:2048"` and explicit unit suffixes such as `max:2MB`, `min:500B`, `between:10KB,2MB`), while preserving synchronous `bool` returns for scalar/collection values and adding file-aware `file_message(field)` formatting.
  - Added single-hop non-blocking `UploadedFile.peek()` / `get_real_size()` with `try...finally` cursor restoration and `is_closed` (`swiftpy/filesystem/uploads/uploaded_file.py`), plus centralized bounded inspection (`FileInspection`, `inspect_uploaded_file(header_bytes=4096)`, `inspect_uploaded_file_size()`, `verify_ooxml_archive()`, `file_inspection_scope()`, `has_valid_image_container_header()`, `detect_executable_mime()`, and `normalize_mime()` alias policy) with per-`Validator` memoization, expanded binary magic-byte signatures, bounded OOXML ZIP entry verification (`[Content_Types].xml` + `word/`/`xl/`/`ppt/`), SVG/XML prolog padding protection, UTF-8 text validation, and format-specific executable isolation (`swiftpy/filesystem/uploads/validators.py`).
  - Added `@overload` signatures on `Request.files()` (`name: str -> list[UploadedFile]`, `name: None -> dict[str, list[UploadedFile]]`), narrowed `Auth.login()` / `Auth.login_using_id()` return types, narrowed `RuleRegistry.register()` target types, and added `ClassVar[bool]` annotations to rule marker attributes.

### Fixed
- **Authentication Security & Calculation Hardening (`swiftpy/auth/auth_manager.py`, `swiftpy/auth/token_blacklist.py`, `swiftpy/auth/throttle.py`, `swiftpy/auth/user_context.py`, `swiftpy/auth/api_key_guard.py`, `swiftpy/auth/jwt_issuer.py`):**
  - Hardened `AuthProxy._verify_credentials_candidate()` to fail closed when credentials supply no column filters or closures (preventing `{"password": "..."}` from running an unfiltered `SELECT * FROM users LIMIT 1`) and reject `UploadedFile` values in credentials.
  - Fixed sub-second and issuer-`leeway` TTL truncation (`math.ceil(exp - time.time()) + leeway`) during JWT revocation in `TokenBlacklist.revoke_token()` and `AuthProxy.logout()`, added same-request context token revocation fallback in `AuthProxy.logout()`, and changed `TokenBlacklist`'s default `local_cache_ttl` to `0.0`s so multi-worker ASGI deployments observe revocations immediately.
  - Fixed `LoginThrottle.retries_left()` to respect global `identifier_max_attempts` lockouts and remaining global quota, and embedded server-enforced expiration timestamps inside HMAC-signed remember-me cookies (`{id}.{token}.{exp}.{sig}`, rejecting expired or legacy 3-part tokens).
- **Multipart Upload Security, Cleanup, Workflow & Pyrefly Diagnostics (`swiftpy/validation/validator.py`, `swiftpy/validation/rules/file.py`, `swiftpy/filesystem/uploads/handlers.py`, `swiftpy/filesystem/uploads/uploaded_file.py`, `swiftpy/http/request.py`, `swiftpy/schemas/base.py`, `swiftpy/core/application.py`, `swiftpy/validation/rules/registry.py`):**
  - Closed wildcard `mimetypes` (`application/*`, `*/*`) magic-byte bypass so declared binary MIME types always fail closed without matching signatures, enforced consistent image container-header checks across `ImageRule`, `MimesRule`, and `MimeTypesRule`, and blocked symlink targets inside `UploadedFile.save(existing_dir)`.
  - Added bounded `max_part_header_size` (default `16 KB`) and `max_parts` (default `1000`) DoS caps to `MultipartParser`, upfront `Content-Length` enforcement in `Request.form()`, RFC 5987 `filename*` and unquoted `filename=` parsing, and fixed `asyncio.CancelledError` temp-spool leaks in `FormData.close()`, `MultipartParser.parse()`, and `Request.close()`.
  - Replaced raw `copy.deepcopy()` in `Validator` with primitive-fast-pathed `_clone_validated_value()`, supported single-file uploads against wildcard rules like `"images.*"`, enforced order-independent `required` precedence over `nullable`, normalized blank `""` to `None` on `nullable` file/image fields, tracked `FormData.empty_file_fields` across `Request.input()`, `BaseSchema`, and `Application._wrap_handler()`, and defaulted file parts without `Content-Type` to `"application/octet-stream"` (RFC 7578).
  - Resolved Pyrefly errors (`[implicit-any-lambda]` in `registry.py`, `[implicit-any-empty-container]` in `request.py`) and cleared all Pyrefly warnings across `swiftpy/auth/`, `swiftpy/schemas/`, `swiftpy/validation/`, `swiftpy/filesystem/uploads/`, and `swiftpy/http/request.py`.

### Changed
- Bumped `swiftpy-framework` package version (`pyproject.toml`), `swiftpy new` dependency floor (`swiftpy/console/commands/new.py`), `tests/console/test_phase9_cli_remediation.py`, `.github/workflows/ci.yml` wheel-smoke typing contracts, `uv.lock`, [Validation DSL & Form Requests](documentations/2026-11-15-validation-and-form-requests.md), [Filesystem Storage, Uploads & Mail](documentations/2026-11-15-filesystem-storage-and-mail.md), [Installation & Quick Start](documentations/2026-11-14-installation-quick-start.md), and [README.md](README.md) to `0.4.1.post2`.

## [0.4.1.post1] - 2026-11-28

### Added
- **`FormRequest[BaseSchema]` & `ValidatedData` / `BaseSchema` Interoperability (`swiftpy/validation/form_request.py`, `swiftpy/validation/validator.py`, `swiftpy/http/request.py`, `swiftpy/schemas/base.py`, `swiftpy/core/application.py`, `swiftpy/http/router.py`):**
  - Made `FormRequest[SchemaT_co]` covariant and generic (defaulting unparameterized subclasses to `Any` on PEP 696 checkers so existing controllers passing `form.validated()` into `BaseSchema` services check cleanly, while `class MyRequest(FormRequest[MySchema]):` and inline `form: FormRequest[MySchema]` infer and return concrete `MySchema` both statically and at runtime).
  - Added automatic `FormRequest.__init_subclass__` binding to `cls.schema_model`, HTTP pipeline hydration (`Application._wrap_handler` + `Router._analyze_handler`), `FormRequest.to_schema(MySchema)`, and overloaded `FormRequest.validated(MySchema)` so `FormRequest` rules (e.g. `unique:...`, mass-assignment filtering) flow straight into typed `BaseSchema` coercion and validation.
  - Added `ValidationResult.validated(MySchema)`, `await request.validate(MySchema)`, and `await request.validate(rules, schema_cls=MySchema)`.
  - Added `to_dict()`, `model_dump()`, `fields_set`, `is_set()`, `to_schema()`, and omitted declared-rule-field `None` fallback on `ValidatedData`, plus `__getitem__`, `__contains__`, `get()`, and `validated()` on `BaseSchema` (without claiming `items`/`keys`/`values` attribute names so payload fields remain unobstructed).

### Fixed
- **Standalone Imports, Auth Static Cleanup, CI Wheel Smoke Check & Version Bump (`swiftpy/database/orm/model.py`, `swiftpy/database/factories.py`, `swiftpy/auth/auth_manager.py`, `.github/workflows/ci.yml`, `pyproject.toml`, `swiftpy/console/commands/new.py`):**
  - Moved `BaseSchema` runtime imports in `swiftpy/database/orm/model.py` and `swiftpy/database/factories.py` under `TYPE_CHECKING` (`_is_schema_instance` TypeGuard) so importing `swiftpy.schemas` standalone in a fresh interpreter never fails with a circular `ImportError`.
  - Fixed `[implicit-any-empty-container]` on `data: dict[str, Any]` in `swiftpy/auth/auth_manager.py`, `[implicit-any-lambda]` in `tests/console/test_phase9_cli_remediation.py`, and fixed `.github/workflows/ci.yml` wheel-smoke `mypy` execution to pass `--python-executable /tmp/swiftpy-wheel-smoke/bin/python` instead of triggering PyPI resolution via `uv run`.
  - Bumped `swiftpy-framework` package version and `swiftpy new` dependency floor to `0.4.1.post1`.

## [0.4.1] - 2026-11-28

### Added
- **Inline Request Validation & Route Parameter Helpers (`swiftpy/http/request.py`, `swiftpy/core/application.py`, `swiftpy/validation/form_request.py`):**
  - Added `await request.validate(schema, messages=None, *, registry=None, stop_on_first_error=False) -> ValidatedData` on `Request`, automatically validating request payloads, raising `ValidationException` (HTTP 422) on failure, and returning `ValidatedData` (supporting both dict and attribute access).
  - Populated `request.path_params` during HTTP and WebSocket dispatch in `Application` and added `request.route(param=None, default=None)` and `FormRequest.route(param=None, default=None)` so controllers and dynamic `FormRequest.rules()` methods can read route parameters cleanly (`"validate"`, `"route"`, and `"path_params"` added to `Request._RESERVED_INPUT_ATTRS`).
- **Unique Validation Enhancements (`swiftpy/validation/rules/unique.py`, `swiftpy/validation/rules/registry.py`):**
  - Added fluent `UniqueRule.ignore(ignore_id, id_column=None)` and support for `Model`, `AuthUser`, and `CurrentUser` instances passed as `ignore_id` (automatically inferring `__primary_key__` and primary key value), while explicitly rejecting boolean `ignore_id` values (`TypeError`).
  - Normalized `"NULL"`, `"null"`, `"None"`, and empty `""` `ignore_id` tokens in `_parse_unique` without shifting `id_column` positionally (e.g. `unique:users,email,NULL,user_id`), and rejected empty 4th `id_column` tokens (`unique:users,email,1,`) or extra trailing positional tokens (`unique:users,email,1,id,extra`) with `ConfigurationError`.
  - Optimized `UniqueRule._fetchval_unique` to execute a single query on the common integer-PK update path (`f"unique:users,email,{id}"`) by binding canonical integer strings as `int` first and falling back to `str`/`int` coercion on `(asyncpg.DataError, TypeError)`.
- **Strict Default `auth().user()` / `Auth.user()` & Explicit `user_or_fail()` (`swiftpy/auth/auth_manager.py`):**
  - Enforced strict runtime behavior matching `@overload` static types on `AuthProxy.user()` and `Auth.user()`: default `auth().user()` and `Auth.user()` (`nullable: Literal[False] = False -> AuthUser`) raise `AuthenticationError("Unauthenticated.")` when unauthenticated or when the active guard mismatches the requested guard, while `nullable=True` (`-> AuthUser | None`) returns `None`.
  - Added `auth().user_or_fail() -> AuthUser` and `Auth.user_or_fail() -> AuthUser` for explicit fail-closed access.
  - Hardened `AuthUser.id` custom `__primary_key__` fallback, `AuthProxy._resolve_user` rejection of empty or all-sensitive dicts, model-aware string PK preservation in `_build_auth_user_from_dict` (`_expects_int_pk`), `is_sensitive_key(...)` stripping across dict/model hydration, and `_is_logged_out()` enforcement in `_adopt_request_state_user()`, `current_user_model()`, `current_user()`, and `AuthProxy._resolve_user()`.

### Fixed
- **Static Typing (`Pyrefly[missing-attribute]` / `mypy --strict`) & CI Typing Gates (`swiftpy/auth/auth_manager.py`, `swiftpy/http/request.py`, `swiftpy/validation/validator.py`, `swiftpy/__init__.py`, `.github/workflows/ci.yml`):**
  - Eliminated `Object of class NoneType has no attribute id` errors on `auth().user().id`, `Auth.user().id`, and legacy facade calls with aligned `@overload` contracts and runtime enforcement, backed by dedicated `tests/typing/test_auth_typing.py` and `tests/typing/test_validation_typing.py` CI checks in both `mypy --strict` and `pyrefly check` (including installed-wheel typing smoke checks).
  - Widened `Request.validate`, `validate()`, and `Validator.__init__` annotations to accept `Mapping[str, Any]` schemas and `Mapping[str, str] | None` custom error message mappings.
  - Updated `swiftpy/__init__.py` `TYPE_CHECKING`, `_EXPORT_MAP`, and `__all__` entries for `AuthProxy`, `AuthUser`, `AuthenticationError`, `current_user_model`, and `set_user_model`.
  - Broke the `swiftpy.http.request` <-> `swiftpy.validation` / `swiftpy.schemas.base` circular import chain cleanly at top-of-file imports (`_is_swiftpy_request` TypeGuard marker).

### Changed
- Bumped `swiftpy-framework` package version (`pyproject.toml`), `swiftpy new` dependency floor (`swiftpy/console/commands/new.py`), `tests/console/test_phase9_cli_remediation.py`, [Installation & Quick Start](documentations/2026-11-14-installation-quick-start.md), [Validation & Form Requests](documentations/2026-11-15-validation-and-form-requests.md), [Authentication & Security](documentations/2026-11-15-authentication-and-security.md), and [README.md](README.md) to `0.4.1`.

## [0.4.0] - 2026-11-27

### Added
- **Migration Alteration & Introspection Helpers (`swiftpy/database/migrations/schema.py`, `blueprint.py`):**
  - Added `Schema.has_columns(table, columns) -> bool` and `Schema.has_index(table, index, type_=None, *, type=None) -> bool` using parameterized PostgreSQL catalog queries (`information_schema.columns` and `pg_index` / `pg_class` / `pg_am` / `pg_attribute`) supporting unqualified or schema-qualified (`"schema.table"`) lookups (also supported in `Schema.has_table` / `Schema.has_column`), index names, exact ordered column sequences, partial indexes, expression indexes (by name), and constraint (`"primary"`, `"unique"`) or PostgreSQL access-method (`"btree"`, `"gin"`, ...) filters.
  - Added `Blueprint.binary(name)` (`BYTEA`) with PostgreSQL hex default literal formatting (`'\x...'::bytea`) for `bytes`/`bytearray`/`memoryview` defaults, and verified `Blueprint.jsonb(name)` (`JSONB`).
  - Widened `Blueprint.drop_column(*names: str | Sequence[str])` so callers can pass either variadic column names or column lists/tuples (`table.drop_column(["votes", "avatar", "location"])`).
  - Added `ColumnDefinition.change()` and `ColumnDefinition.using(expression)` with PostgreSQL `ALTER COLUMN` compilation in `SchemaGrammar._compile_modify_column` (drops omitted column check constraints, defaults, and comments cleanly; idempotently refreshes `.unique()` constraints; emits `TYPE ... [USING ...]`, `SET`/`DROP NOT NULL`, `SET DEFAULT`, `unsigned`/`enum` check constraints, unique/index constraints, and `COMMENT ON COLUMN`). Added explicit guards rejecting `.change()`/`.using()` inside `Schema.create` and `.change()` on auto-incrementing identity columns.
- **Model Factories & Seeders Interop (`swiftpy/database/factories.py`, `swiftpy/database/orm/model.py`, `swiftpy/__init__.py`):**
  - Added typed `Factory[T]`, `FactoryBatch[T]`, `Fake`, and `Sequence` (with typed `@overload`s for index callbacks and `.state()` callbacks) utilities plus `Model.factory(count=None)` (`Model.factory() -> Factory[Self]` returning `Self`; `Model.factory(n)` / `.count(n) -> FactoryBatch[Self]` returning `list[Self]`).
  - Wrapped `Factory._create_many()` inside re-entrant `db.transaction()` (with savepoints inside nested transactions) so partial/nested relationship or hook failures roll back atomically with zero orphaned records, added a call-scoped recursion depth guard (`_MAX_FACTORY_DEPTH`) raising `RecursionError` on circular factory definitions, hardened `.for_()` / `.has()` / `.has_<relation>()` validation and package-scoped convention discovery (`database/factories/<subpkg>/<model>_factory.py` & `Model.__factory__` checks), and cleaned up unawaited coroutines on async hook misuse during sync `.make()`.
  - Supports `.definition()`, custom state helper methods via `.state(...)`, `.sequence(...)`, `Sequence(idx_callback)`, `.seed(int)`, `.raw()`, `.make()`, `await .create()`, sync/async `.after_making()` and `.after_creating()` hooks, nested factory attribute references, `.has()` / dynamic `.has_<relation>()` (`HasMany`/`HasOne`), `.has_attached()` (`BelongsToMany` pivot attributes), `.for_()` / `.for_<relation>()` (`BelongsTo`), and factory resolution via `Model.__factory__`, `_FACTORY_REGISTRY`, disk convention discovery (`database/factories/<model>_factory.py`), and `_DefaultModelFactory` fallback (all strictly Pythonic `snake_case`, no `camelCase` aliases).
- **CLI Factory Generators (`swiftpy/console/commands/make.py`, `swiftpy/console/stubs/factory.stub`):**
  - Added `swiftpy make:factory <Name>` (`--model`, `--path`, `--force`) writing to `database/factories/` and added `-f` / `--factory` and `--factory-path` flags to `swiftpy make:model`. Starter projects created with `swiftpy new` intentionally do not pre-create `database/factories/` until a factory is generated.

### Changed
- Bumped `swiftpy-framework` package version (`pyproject.toml`), `swiftpy new` dependency floor (`swiftpy/console/commands/new.py`), and `tests/console/test_phase9_cli_remediation.py` to `0.4.0`.

### Documentation
- Updated [Database Schema, `Blueprint` & Migrations](documentations/2026-11-19-database-schema-and-blueprint.md), [Database Query Builder, Migrations & Seeders](documentations/2026-11-15-database-query-builder-and-migrations.md), [Active Record ORM & Relationships](documentations/2026-11-15-orm-models-and-relationships.md), [CLI & Testing](documentations/2026-11-19-cli-and-testing.md), [Installation & Quick Start](documentations/2026-11-14-installation-quick-start.md), and [README.md](README.md) with v0.4.0 migration helpers, model factories, CLI commands, and upgrade instructions.

## [0.3.9] - 2026-11-27

### Changed
- **Scaffolding Static Analysis Hardening (`swiftpy/console/commands/new.py`, `pyproject.toml`):**
  - Replaced global `ignore_missing_imports = true` and `follow_imports = "silent"` under `[tool.mypy]` in `swiftpy new` (`_get_pyproject_toml`) with scoped `[[tool.mypy.overrides]]` for untyped third-party packages (`asyncpg`, `aiosmtplib`, `jinja2`, and `disallow_untyped_calls = false` for `redis.*`). Because Pyrefly imports `[tool.mypy]` when `pyrefly.toml` is absent, removing global `ignore_missing_imports = true` ensures Pyrefly immediately reports `[missing-import]` when a host IDE interpreter lacks `swiftpy-framework` instead of silently replacing `Model` with `Unknown` and triggering misleading `[no-any-return-implicit]` errors on repository methods.
  - Expanded `[tool.ruff.lint.per-file-ignores]` in `pyproject.toml` and `swiftpy new` to cover `"app/models/**/*.py" = ["RUF012"]`, `"app/**/models/**/*.py" = ["RUF012"]`, and `"tests/**/*.py" = ["RUF012"]`, allowing models in standard, feature-grouped, and test directories to define `__fillable__ = [...]`, `__guarded__ = [...]`, and `__hidden__ = [...]` without `typing.ClassVar`.
  - Bumped `swiftpy-framework` package version and `swiftpy new` dependency floor to `0.3.9`.

### Added
- **Static Typing, Wheel Packaging & GitHub CI Pyrefly Gates (`tests/typing/test_orm_typing.py`, `tests/console/test_new_command.py`, `.github/workflows/ci.yml`):**
  - Added `typing.assert_type` assertions across direct `Model` query chains, repository methods, and relationship chains (`HasMany`, `BelongsTo`) verified under both `mypy --strict` and `pyrefly check --error=no-any-return-implicit`.
  - Added `test_py_typed_marker_present_in_package_and_wheel_config` verifying `swiftpy/py.typed` exists on disk, in Hatchling wheel config, and inside built wheel artifacts (`dist/swiftpy_framework-*.whl`).
  - Added `Run Pyrefly` and isolated wheel `py.typed` + `swiftpy new` Pyrefly smoke-test verification to `.github/workflows/ci.yml`.

### Documentation
- Updated [ORM Models & Relationships](documentations/2026-11-15-orm-models-and-relationships.md), [Installation & Quick Start](documentations/2026-11-14-installation-quick-start.md), [CLI & Testing](documentations/2026-11-19-cli-and-testing.md), and [README.md](README.md) with guidance on `ClassVar`-free model metadata (`__fillable__`, `__guarded__`, `__hidden__`), zero-`.venv` host Python installation (`python -m pip install -U swiftpy-framework`) for Dockerized IDE type checking, and avoiding global `ignore_missing_imports = true` with Pyrefly.

## [0.3.8] - 2026-11-25

### Added
- **Source-Level ORM & Relationship Static Typing (`Model`, `ModelQueryBuilder[T]`, `RelationshipQueryBuilder[T]`, `SingleRelationshipQueryBuilder[T]`):** Propagated concrete `Model` types through `Relation._related_cls`, `_get_target_model_typed()`, `Relation.build_lazy_query() -> ModelQueryBuilder[T]`, `_BaseRelationshipQueryBuilder[T]` (explicit typed forwarding for all `ModelQueryBuilder[T]` fluent and terminal methods), `RelationshipQueryBuilder[T].__await__() -> Generator[Any, None, list[T]]`, and `SingleRelationshipQueryBuilder[T].__await__() -> Generator[Any, None, T | None]`. Application repositories (`model = YourModel`), direct model query chains (`DocVersion.with_(...).order_by(...).get()`), and relationship chains infer concrete return types in Pyrefly (including `no-any-return-implicit`), Mypy (`--strict`), and Pyright without requiring user-side `Generic`, `TypeVar`, `Self`, or `model: type[...]` boilerplate.
- **Covariant Inputs & Schema Parity Across Query Builders and Relations:** Widened `QueryBuilder` / `ModelQueryBuilder` / `Model` filter and write APIs (`where_in`, `or_where_in`, `where_not_in`, `or_where_not_in`, `insert`, `insert_returning`, `update`, `upsert`, `increment`, `decrement`, `first_or_create`, `update_or_create`, `select_raw`, `having_raw`, `or_having_raw`) to accept covariant `Mapping[str, Any]` / non-string `Sequence[Any]` and `ModelQueryBuilder[Any]` subqueries while continuing to reject `str`/`bytes`/`bytearray`/`memoryview` in `IN`/`NOT IN`. Added `BaseSchema` support to `ModelQueryBuilder.update()`, `Model.first_or_create()`, `Model.update_or_create()`, `RelationshipQueryBuilder.create()`, and `RelationshipQueryBuilder.update()`.

### Fixed
- **Pyrefly ORM Compliance (`swiftpy/database/orm/model.py`):** Annotated empty vector return in `_coerce_db_value()` and guarded `isinstance(other, Model)` in `Model.__eq__()` so `swiftpy/database/` passes Pyrefly cleanly.

### Changed
- **Packaging & Scaffolding:** Bumped `swiftpy-framework` to `0.3.8` (`pyproject.toml`, `uv.lock`), bumped the `swiftpy new` dependency floor to `"swiftpy-framework>=0.3.8"`, and simplified `repository.stub` to zero-boilerplate `model = YourModel` repository guidance.

### Documentation
- Updated [ORM Models & Relationships](documentations/2026-11-15-orm-models-and-relationships.md), [Application Schemas](documentations/2026-11-19-application-schemas.md), [Database Pool, Query Builder & Transactions](documentations/2026-11-15-database-query-builder-and-migrations.md), [CLI & Testing](documentations/2026-11-19-cli-and-testing.md), [Application Architecture & Project Structure](documentations/2026-11-21-application-architecture-and-project-structure.md), [Installation & Quick Start](documentations/2026-11-14-installation-quick-start.md), and [README.md](README.md) for zero-boilerplate repository typing, typed relationship chains, `BaseSchema` query-builder/relation interop, covariant `Mapping`/`Sequence` inputs, Pyrefly/Mypy commands, and `>=0.3.8`.

## [0.3.7] - 2026-11-25

### Added
- **PEP 561 Static Typing Support (`swiftpy/py.typed`):** Added the PEP 561 `py.typed` marker packaged into distributions, and updated `Model` / `ModelQueryBuilder[T]` fluent query annotations so repository chains (`await self.model.with_(...).where(...).first()` and `.get()`) preserve concrete model return types in Pyrefly, Mypy, and Pyright.
- **Declarative Application Schemas (`swiftpy.schemas`):** Added zero-dependency declarative schema module exporting `BaseSchema`, `Schema` (alias of `BaseSchema`), `Field`, `SchemaField`, `SchemaFieldInfo`, `@field_validator`, and `@model_validator` with `@dataclass_transform(kw_only_default=True, field_specifiers=(Field, SchemaField, SchemaFieldInfo))`.
  - Supports automatic type coercion (`str`, `int`, `float`, `bool`, `Decimal`, `UUID`, `date`, `datetime`, `time`, `Enum`, `IntEnum`, `Literal`, `Annotated`, unions, nested schemas, and container generics) and `Field(...)` constraints (`gt`, `ge`, `lt`, `le`, `multiple_of`, `min_length`, `max_length`, `pattern`, `strip_whitespace`, `to_lower`, `to_upper`, `alias`, `exclude`, `default_factory`), raising HTTP 422 `ValidationException` on failure.
  - Added `.validate()`, `.from_dict()`, `.model_validate()`, `await .from_request()`, `.from_model()`, `.to_dict(exclude_none=..., exclude_unset=..., by_alias=...)`, `.model_dump()`, `.fields_set`, and `.is_set()`.
- **HTTP Schema Auto-Injection & Serialization (`Router`, `Container`, `Application`, `Response`):** Route functions and controller handlers declaring a `BaseSchema` / `Schema` parameter automatically parse JSON, `application/x-www-form-urlencoded`, or `multipart/form-data` payloads into the validated schema before execution; unbound `BaseSchema` subclasses are excluded from DI auto-wiring; handlers returning `BaseSchema` (or `list[BaseSchema]`) auto-serialize to JSON (including `set` / `frozenset` -> JSON arrays via `_json_default`).
- **ORM & Auth Interoperability:** `Model.create()`, `Model.force_create()`, `model.update()`, and `model.force_update()` accept `BaseSchema` instances directly (`to_dict()` on create with keyword overrides, `to_dict(exclude_unset=True)` on update to preserve omitted fields); `Auth.attempt()`, `Auth.attempt_when()`, and `Auth.once()` (along with `AuthManager` / `AuthProxy`) accept `BaseSchema` payloads; and `isset()` resolves canonical schema fields, aliases, nested schemas, and `__extra_fields__`.
- **Schema Hardening & Performance:** `BaseSchema` tracks post-validation field mutations in `__fields_set__`, enforces `Annotated[T, Field(...)]` constraints inside generic collections, normalizes mixed `Decimal`/float bounds, rejects `_`-prefixed keys and prevents method shadowing under `extra = "allow"`, supports single-mapping and positional runtime constructors, skips `copy.deepcopy()` on immutable defaults, and avoids duplicate `request.input(_preload=True)` body parsing when handlers take both `Request` and `BaseSchema`/`FormRequest`.

### Changed
- **CLI Scaffolding (`make:schema`, `make:repository`, `swiftpy new`):** Updated `schema.stub` and starter `app/schemas/user_schema.py` to generate declarative `BaseSchema` DTOs (`UserCreateSchema` / `UserResponseSchema`), updated `repository.stub` with typed `model: type[YourModel]` guidance, and bumped the `swiftpy-framework` dependency floor to `>=0.3.7` (package version `0.3.7`).

### Documentation
- Updated Application Schemas, Validation & Form Requests, HTTP Routing, ORM Models, CLI & Testing, Application Architecture, and Installation Quick Start guides for `swiftpy.schemas`, typed repositories, and `0.3.7`.

## [0.3.6] - 2026-11-24

### Added
- **Query Builder Predicates:** Added `where_column()`, correlated `where_exists()` / `where_not_exists()` (including OR variants), grouped `where_any()` / `where_all()` / `where_none()`, and `where_past()` / `where_future()` with ORM parity.
- **JSON Query Support:** Added strict `column->path` expressions for `where()`, `where_in()` and query-builder `update()` keys, plus JSON containment, key-existence, and array-length helpers with ORM parity. JSON paths are bound as PostgreSQL `text[]`; JSON path updates do not create missing intermediate parents.
- **Query Builder Unions & Row Locks:** Added `union()` / `union_all()` to `QueryBuilder`, plus `shared_lock()` / `lock_for_update()` on query builders and model queries. Row locks require an active transaction; unsupported lock combinations and union terminals raise `QueryError`.
- **Query Debugging:** Added `to_raw_sql()`, `dump()`, `dump_raw_sql()`, `dd()`, and `dd_raw_sql()` to `QueryBuilder` and `ModelQueryBuilder`, plus the exported `QueryDumpError`. Rendered SQL and logged bindings are for development/debugging only and must not be executed or used to build queries.

### Changed
- **Packaging & Scaffolding:** Bumped `swiftpy-framework` and the `swiftpy new` dependency floor to `0.3.6`.

## [0.3.5] - 2026-11-23

### Added
- **Proxy-Aware Client IP Detection (`swiftpy.http.client_ip`, `swiftpy.http.request`, `swiftpy.websockets.connection`, `swiftpy.auth.auth_manager`):**
  - Added pure stateless resolver module `swiftpy.http.client_ip` (`parse_trusted_proxies`, `extract_trusted_proxies_from_config`, `resolve_client_ip`) defaulting `http.trusted_proxies` fail-safely to `[]` via [`config/http.py`](config/http.py) (`TRUSTED_PROXIES`, `HTTP_TRUSTED_PROXIES`).
  - Added dual instance/class descriptor `request.ip()` and `Request.ip()` on `Request`, `WebSocketConnection.ip()`, WebSocket handshake `Request` context binding in `Application`, and unified `Auth` / `LoginThrottle` IP extraction via `req.ip() or "unknown"`.
  - Enforces strict CIDR validation (`strict=True`), IPv4-mapped IPv6 unwrapping (`::ffff:172.30.0.5` -> `172.30.0.5`), right-to-left `X-Forwarded-For` traversal with header/hop bounds (`4096` bytes / `32` hops) and port/zone-ID/hostname rejection, and conservative resolution to direct peer (without consulting `X-Real-IP`) whenever `X-Forwarded-For` is malformed, empty, or all-trusted.
- **Native Task Scheduler (`swiftpy.scheduling`):**
  - Added zero-dependency strict 5-field Vixie cron + IANA `ZoneInfo` engine (`cron.py`: macros, ranges, steps, lists, named month/weekday aliases, DOM/DOW OR rule, impossible calendar date rejection with `InvalidCronError`, DST spring-forward/fall-back handling with `fold=0` single firing, `UTC` default).
  - Separated persistent `ScheduleRecord` definitions from `ScheduleOccurrence` execution lifecycles (`pending` -> `claimed` -> `dispatch_pending` -> `dispatched` -> `running` -> `completed` | `failed` | `skipped` | `cancelled`).
  - Added fluent `Schedule` facade, `Scheduler` singleton, `scheduler()` helper, and builders (`cron`, `every_minute`, `every(N).seconds()/minutes()/hours()/days()`, `hourly`, `hourly_at`, `daily`, `daily_at`, `weekly`, `weekly_at`, `monthly`, `monthly_at`, `schedule(at=...)`, `delay(seconds=...)`, `@scheduler.task(...)`, `upsert()`, `update()`, `enable()`, `disable()`, `cancel()`, `get()`, `list_schedules()`, `get_occurrence()`).
  - Added durable `RedisScheduleStore` on `REDIS_QUEUE_DB` (`swiftpy_schedule:`) using atomic Lua scripts (`SAVE_SCHEDULE_LUA`, `CLAIM_DUE_LUA`, `RECLAIM_PENDING_LUA`, `CONFIRM_DISPATCHED_LUA`, compare-and-del `RELEASE_OVERLAP_LOCK_LUA`, monotonic state guards, bounded occurrence history + retention TTLs), plus non-durable process-local `MemoryScheduleStore` (`is_durable = False`, production `ConfigurationError` guard unless opted in) and typed `scheduler.*` lifecycle events (`ScheduleRegistered`, `ScheduledTaskDue`, `ScheduledTaskDispatched`, `ScheduledTaskSkipped`, `ScheduledTaskCompleted`, `ScheduledTaskFailed`).
  - Integrated `QueueWorker` (`running` / `completed` / `failed` hooks, retry overlap lock retention, DLQ lock release, standalone worker Redis prefix resolution), `FrameworkServiceProvider` (`schedule.auto_start = False` default, `SCHEDULE_AUTO_START=true`, clean loop cancellation on shutdown), and CLI commands `schedule:list [--app] [--json] [--prefix]`, `schedule:run [--app] [--limit] [--prefix]`, and `schedule:work [--app] [--sleep] [--max-ticks] [--prefix]`.

### Changed
- **Packaging, Configuration & Scaffolding:** Bumped `swiftpy-framework` and `swiftpy new` dependency floor to `0.3.5`, added [`config/http.py`](config/http.py) and [`config/schedule.py`](config/schedule.py), added `SCHEDULE_*` keys to [`.env.example`](.env.example), and updated `swiftpy new` templates accordingly.

### Fixed
- **`Application(trusted_proxies="a,b")`:** a comma-separated string passed validation but was stored in config as a single invalid entry, making every `request.ip()` (and therefore `Auth.attempt`) raise `ConfigurationError`. The normalized network list is now stored.
- **Scheduler wake-up cost:** the scheduler loop no longer lists every schedule per iteration; it reads the earliest due time through the new `ScheduleStore.next_due_at()` (`ZRANGE ... 0 0` on Redis) and backs off instead of spinning when overdue work cannot be claimed.
- **Overlap lock lifetime:** `without_overlapping()` locks are re-armed to their full `lock_ttl` when the worker starts the job, kept alive by a worker heartbeat while the job runs, and extended across retry backoff delays, so queue wait time or long runs no longer allow overlapping executions. Added `ScheduleStore.extend_overlap_lock()` (token-verified compare-and-pexpire).
- **Duplicate delivery:** `QueueWorker` acknowledges and skips a scheduled job whose occurrence has already completed. Delivery stays at-least-once; use `job.data["_swiftpy_schedule_occurrence"]` as an idempotency key for non-idempotent work.
- **Request/Scheduler internals:** `request.ip()` is memoized per request, `_instantiate_job_class` no longer relies on `assert`, and the production `memory` schedule-driver guard is shared through `ensure_memory_driver_allowed()`.

### Security
- **Login throttle (`LoginThrottle`):** IPv6 clients are bucketed by `/64` (IPv4-mapped IPv6 collapses to IPv4) so rotating addresses inside one prefix cannot bypass lockouts; the per-key generation counter now expires (`2 * (lockout_seconds + decay_seconds)`) instead of living forever; added optional identifier-wide cap across all IPs via `auth.throttle.identifier_max_attempts` / `identifier_window_seconds` (`AUTH_THROTTLE_IDENTIFIER_MAX_ATTEMPTS`, `AUTH_THROTTLE_IDENTIFIER_WINDOW_SECONDS`; disabled by default because it lets an attacker lock a known account for `lockout_seconds`).
- **Signed schedules:** schedule records now carry an HMAC-SHA256 `signature` (APP_KEY, previous keys accepted) over `task_kind`, `task_name`, `args`, `kwargs`, and `queue`. The signature is copied onto each occurrence and verified before a job is built; tampered or unsigned records (for example rewritten directly in Redis) are marked `failed` with `ScheduleSignatureError` and never pushed. Schedules registered before an `APP_KEY` was configured must be re-registered.

### Documentation
- Added dedicated Task Scheduler user guide [`documentations/2026-11-22-task-scheduling.md`](documentations/2026-11-22-task-scheduling.md) and updated Requests & Responses, WebSockets, Authentication & Security, Cache/Events/Queues, CLI & Testing, Installation Quick Start, [`docs/2026-11-14_documentation_plan.md`](docs/2026-11-14_documentation_plan.md), and [`README.md`](README.md) for `v0.3.5`.

## [0.3.1] - 2026-11-22

### Added
- **Credential Authentication Facade (`swiftpy.auth.auth_manager.Auth` & `AuthProxy`):**
  - Added `Auth.attempt(credentials, remember=False)` verifying non-password column conditions against the resolved `User` model (`auth.model` / `app.models.user.User`) with non-blocking `Hash.check_async()` (and constant-time dummy bcrypt execution when no user matches), automatically coercing `1`/`0` integers to Python `bool` for PostgreSQL `BOOLEAN` fields (e.g., `{"email": email, "password": password, "active": 1}`), issuing JWT pairs when configured, and binding task-scoped `Context` / `CurrentUser`.
  - Added `Callback` wrapper supporting closure conditions inside credentials dictionaries (`Callback(lambda q: q.has("activeSubscription"))` as key or callable value) and post-lookup inspection via `Auth.attempt_when(credentials, callback, remember=False)` / `attemptWhen(...)` for sync or async predicates.
  - Added persistent "Remember Me" cookie sessions (`remember=True` on `attempt`, `attempt_when`, `login`, `login_using_id`): `Blueprint.remember_token()` (`VARCHAR(100) NULL`), `User.remember_token: str | None = None` (`__hidden__` & `SENSITIVE_USER_KEYS`), HMAC-SHA256 signed `HttpOnly` `swiftpy_remember` cookies queued onto HTTP responses via `Application`, `require_jwt()` / passive cookie authentication, `Auth.via_remember()` / `viaRemember()`, and DB/cookie invalidation in `AuthProxy.logout()` / `logout_all()`.
  - Added `Auth.login(user, remember=False)`, `Auth.login_using_id(user_id, remember=False)` (plus `loginUsingId` and `login_sing_id` aliases), `Auth.once(credentials)`, and `Auth.once_using_id(user_id)` / `onceUsingId` (authenticating current task `Context` only with no cookies, no `remember_token` mutation, and no `Login` event).
  - Added `Request.cookies` and `Request.cookie(name, default=None)` in `swiftpy.http.request`.
- **Auth Lifecycle Events (`swiftpy.auth.events`):** Added `Attempting`, `Authenticated`, `Login`, `Failed`, `Logout`, and `Lockout` dataclasses dispatched as both typed event classes and `"auth.<name>"` dotted aliases (with sensitive credential fields stripped from event payloads).
- **Default Login Throttling (`swiftpy.auth.throttle.LoginThrottle`, `TooManyRequestsError`):** Added HTTP `429 TooManyRequestsError` (with `Retry-After` header) in `swiftpy.http.exceptions` / `swiftpy.core.exceptions` / `swiftpy.auth.exceptions` and enabled cache-backed `LoginThrottle` (`max_attempts=5`, `decay_seconds=60`, `lockout_seconds=60`) by default in `Auth.attempt()` and `Auth.attempt_when()`, with `Auth.too_many_attempts()`, `Auth.available_in()`, `Auth.clear_throttle()`, `config/auth.py` (`remember`, `throttle`), `.env.example`, and `swiftpy new` scaffolding updates.
- **ORM Relationship Existence Queries (`swiftpy.database.orm.model`):** Added `has()`, `or_has()`, `doesnt_have()`, `or_doesnt_have()`, `where_has()`, `or_where_has()`, `where_doesnt_have()`, and `or_where_doesnt_have()` on `ModelQueryBuilder` and `Model` supporting `HasOne`, `HasMany`, `BelongsTo`, `BelongsToMany`, `camelCase`/`snake_case` relation lookup, dot-nested relation chains, count operators, and NULL-safe PostgreSQL `NOT IN` compilation.

### Changed
- **Packaging & Scaffolding:** Bumped `swiftpy-framework` to `0.3.1`, refreshed `uv.lock`, updated `create_users_table` migration and `app/models/user.py`, and updated `swiftpy new` templates to emit `"swiftpy-framework>=0.3.1"`, `table.remember_token()`, `User.remember_token`, and default `remember` / `throttle` config sections.

### Fixed
- **`JWTIssuer` Class-Level Facade Calls (`swiftpy.auth.jwt_issuer.JWTIssuer`):** Fixed a `v0.3.0` regression where calling `await JWTIssuer.refresh_token_pair(...)` (or `issue_token`, `issue_access_token`, `issue_refresh_token`, `issue_token_pair`, `decode_token`) directly on the `JWTIssuer` class raised `TypeError: missing 1 required positional argument: 'self'`. Direct class calls now resolve the active container's `JWTIssuer` singleton (or construct one from `Config` without global state) while preserving bound instance calls (`issuer.refresh_token_pair(...)`).

### Documentation
- Updated Authentication & Security, Active Record ORM & Relationships, Database Schema & `Blueprint`, Installation Quick Start, and `README.md` for `v0.3.1`.

## [0.3.0] - 2026-11-22

### Added
- **Routing & Controller DI Ergonomics (`swiftpy.http.router`, `swiftpy.core.application`):** Added dual decorator + direct handler binding across `Router`, `RouteGroup`, and `Application` (`router.get("/posts", PostController.index)`, `@router.get("/posts")`, `app.get("/posts", PostController.index)`), plus automatic per-request container resolution for unbound controller methods (`controller_cls` resolved once cleanly at compile/dispatch and instantiated isolated per request). Rejects passing raw controller classes directly with `RouteRegistrationError`.
- **Prompt Versioning & `messages` Templates (`swiftpy.ai.prompts`, `swiftpy.ai.client`):** Added `Prompt` facade (`Prompt.load("summarise.v2", ...)`, `await Prompt.aload(...)`, `Prompt.load_messages(...)`, `Prompt.aload_messages(...)`), module-level `messages` list support (`.py` sequences or zero-arg callables of role/content dicts or `Message` objects), `ai.prompts.path` config resolution, multi-message appending in `AIClient.prompt()` / `AIClient.aprompt()`, compiled cache round-tripping for `messages` lists and dotted versioned names, and exports via `swiftpy.ai.prompts`, `swiftpy.ai`, and top-level `swiftpy`.
- **CLI AI Generators (`make:agent`, `make:tool`, `make:prompt`):** Added `agent.stub`, `tool.stub`, `prompt.stub` and `swiftpy make:agent`, `swiftpy make:tool`, and `swiftpy make:prompt` (supporting nested folders and versioned `.v2` filenames such as `summarise.v2` with strict path-traversal and extension guards).
- **Starter Scaffolding Alignment (`swiftpy new`):** Scaffolded `app/ai/{agents,tools,pipelines,providers,vectorstores,observers}/` (`AssistantAgent` and `SystemStatusTool`), `prompts/{summarise.py,classify.py}`, `UserController` + `UserResource` + `UserResponseSchema` -> `routes/api.py` (`router.get("/users", UserController.index)`), and `config/ai.py` (`prompts.path`, `prompts.cache`, `http`).

### Changed
- **Stubs & Resource Invariance (`swiftpy/console/stubs/`):** Refined `controller.stub`, `service.stub`, `repository.stub`, `schema.stub`, and `resource.stub` (typing `collection(cls, items: Iterable[Any])` for `mypy --strict` variance compatibility and removing unused imports).
- **Packaging:** Bumped `swiftpy-framework` package version and `swiftpy new` dependency floor to `0.3.0`.

### Removed
- **Admin Dashboard (`swiftpy.admin`, `views/admin/`):** Completely removed the built-in HTML Admin Dashboard package (`swiftpy/admin/`), admin HTML templates (`views/admin/`), `AdminSite`/`ModelAdmin`/`AdminSessionStore` exports and scaffolding references, while preserving `app/http/middleware/admin_middleware.py` (`is_admin` API guard) and `views/mail/template.html`.

### Documentation
- Added [`documentations/2026-11-21-application-architecture-and-project-structure.md`](documentations/2026-11-21-application-architecture-and-project-structure.md) covering the full layered `app/` architecture, `Request` vs. `Schema` vs. `Resource` vs. `Model`, Patterns A–D + feature grouping, `app/ai/` and `prompts/`, decision table, Golden Rule, and verified CRUD walkthrough.
- Updated Installation Quick Start, HTTP Routing, Application Schemas, AI Subsystem, CLI & Testing, Authentication, Filesystem/Mail, CORS, WebSockets, `README.md`, and `docs/2026-11-14_documentation_plan.md` for `v0.3.0`.

## [0.2.2] - 2026-11-21

### Added
- **ORM (`Model.update` & `Model.force_update`):** Added async `update()` and `force_update()` methods on `Model` instances accepting either a mapping (`await user.update({"name": "Alice"})`) or keyword attributes (`await user.update(name="Alice")`). Respects `__fillable__` / `__guarded__`, updates `updated_at`, short-circuits cleanly on unchanged attributes, fires `updating` / `updated` events, and raises `PrimaryKeyError` on unsaved instances. Existing query-builder `Model.where(...).update(...)` remains unchanged.
- **Helpers (`isset()`):** Added `isset(data, *keys)` in `swiftpy.helpers` (and re-exported from top-level `swiftpy`) to test non-`None` key, index, dot-path, and attribute existence across mappings, sequences, sets, `Request`, `FormData`, `FormRequest` (inspecting only actual form input), `ValidatedData`, `Config`, loaded `Model` fields/relations (without triggering lazy loads on unloaded relations or exposing `_`-prefixed private attributes), and generic Python objects.
- **HTTP (`Request.has_file`):** Added `request.has_file(name)` returning a dual sync/awaitable result (`if request.has_file("image"):` and `if await request.has_file("image"):`, plus direct boolean serialization in `encode_json` / `json_response`) with targeted multipart pre-loading when `Application` detects `has_file` usage on a route, while keeping non-`has_file` multipart routes lazy (`multipart_body_calls == 0`).

### Changed
- **Auth (`JWTIssuer` / Config / Scaffolding):** Increased default `JWT_ACCESS_TTL` / `access_token_ttl` from `900` (15 minutes) to `3600` seconds (60 minutes) across `JWTIssuer`, `config/auth.py`, `.env.example`, and `swiftpy new` templates while retaining `JWT_REFRESH_TTL=604800` (7 days), and added strict positive-integer validation for `access_token_ttl` and `refresh_token_ttl`.
- **Routing (`MethodNotAllowedError`):** Updated 405 error detail wording in `Router` from `"Method '...' not allowed for path '...'"` to `"Method '...' not allowed for route '...'"` to match framework routing terminology.
- **Packaging & Scaffolding:** Bumped `swiftpy-framework` package version and `swiftpy new` dependency floor to `0.2.2`.

### Documentation
- Added dedicated CORS guide [`documentations/2026-11-21-cors.md`](documentations/2026-11-21-cors.md) covering `CORSMiddleware` / `CORS`, `config/cors.py` and `.env` / `CORS__*` configuration, global vs. `Router`/`RouteGroup` attachment (including ordering ahead of `JWTGuard`), preflight `OPTIONS` handling, `Vary: Origin`, exact origin matching, wildcard + credentials (`G-3`) enforcement, and `TestClient` verification; cross-linked from [the HTTP routing guide](documentations/2026-11-15-http-routing-middleware-and-exceptions.md) and [README.md](README.md).
- Updated ORM, Auth, Core Helpers, HTTP Routing, Request/Response, Filesystem Upload, and Installation guides for `v0.2.2`.

## [0.2.1] - 2026-11-20

### Fixed
- **`CurrentUser` and `auth()` after an access token is issued (`swiftpy.auth`):** `JWTIssuer.issue_token(token_type="access")`, `issue_access_token()`, `issue_token_pair()` and `refresh_token_pair()` now bind the user into the request `Context` and `request.state`, so an already-injected `CurrentUser` and `auth().check()` / `id()` / `user()` work immediately (for example inside `/login` or `/refresh`). Refresh tokens never bind a user, and issuing a token for a different subject never replaces an already-authenticated user.
- `FrameworkServiceProvider` now registers `CurrentUser` as a scoped binding, so injecting `CurrentUser` works with `auto_discover_providers=False`.

### Added
- `JWTIssuer` token methods accept a saved `Model`, a mapping with `id`/`sub`, or a plain id as `subject`, plus an optional `user=` keyword (`Model` or mapping). A `user=` that does not match the subject, or a model without a primary key, raises `ValueError`. Sensitive keys and `__hidden__` fields are never bound.
- Opt-in `auth.hydrate_user` (`AUTH_HYDRATE_USER`, default `false`): `require_jwt()` / `JWTGuard` load the User model by `sub` (one query per request, degrading to token claims with a warning on database errors) so sub-only tokens expose every non-hidden field.
- Opt-in `auth.passive_resolution` (`AUTH_PASSIVE_RESOLUTION`, default `false`): routes without a guard resolve a valid Bearer access token into `CurrentUser` / `auth()` when the default guard is `jwt`. Revoked, expired or invalid tokens stay guests.
- New internal module `swiftpy.auth.user_context` shared by `JWTIssuer`, `require_jwt()` and `AuthManager`; `resolve_user_model_class` is still exported from `swiftpy.auth`, `swiftpy.auth.auth_manager` and `swiftpy.auth_manager`.

### Changed
- `require_jwt()` now returns the bound user dictionary (token claims plus model fields when hydrated) instead of the raw claims dictionary.
- Generated projects (`swiftpy new`) include `hydrate_user` / `passive_resolution` in `config/auth.py`, matching `.env` keys, and depend on `swiftpy-framework>=0.2.1`.

### Documentation
- Updated [`documentations/2026-11-15-authentication-and-security.md`](documentations/2026-11-15-authentication-and-security.md) with issuing-time context binding, `hydrate_user`, `passive_resolution`, and the `CurrentUser.id` vs `auth().id()` typing note.

## [0.2.0] - 2026-11-19

### Added
- **Structured Asynchronous Logging (`swiftpy.logging` / `Log`):**
  - Added the `swiftpy.logging` package (`Log`, `LogManager`, `ChannelLogger`, `DEFAULT_LOG_FORMAT`, `parse_log_level`, `resolve_log_path`) and exported `Log` from top-level `swiftpy`.
  - Wrapped concrete handlers (`single`, `daily` via `TimedRotatingFileHandler`, `stderr` supporting `"stderr"`/`"stdout"`/writable streams, and recursive cycle-checked `stack`) behind bounded `queue.Queue` (`queue_size=10_000` default) + `QueueHandler` + `QueueListener(..., respect_handler_level=True)` so request coroutines never block on file I/O.
  - Added automatic recursive redaction of sensitive credential keys (`password`, `secret`, `token`, `api_key`, `authorization`, `pepper`, etc.) in structured `Log` keyword context.
  - Wired `LogManager` startup first (with failure rollback) and shutdown flush/stop last in `FrameworkServiceProvider`, with per-`Application` isolation for internal channel loggers and framework `swiftpy.*` records.
- **Validation Ergonomics (`swiftpy.validation`):**
  - Added `ValidatedData` (`dict[str, Any]` subclass with recursive dot attribute access and dict compatibility, keeping bracket access safe for keys matching `dict` method names).
  - Updated `validate(data_or_request, schema, ...)` to extract JSON, form, or query input automatically when given a `Request`, added `ValidationResult.raise_if_failed()`, `ValidationResult.first_errors()`, and `stop_on_first_error` support on both `validate()` and `FormRequest`.
  - Added `ValidationException.first_field()`, `first_error()`, `first_errors()`, `is_single`, and `single()` returning single-error `{"message": ..., "field": ...}` responses cleanly.
- **HTTP Request, Router & Exception Ergonomics (`swiftpy.http` / `swiftpy.core`):**
  - Added `Request.scheme`, `Request.input()`, `Request.all()`, `Request.get()`, `Request.has()`, and dynamic `request.<field>` attribute lookup over pre-loaded non-multipart input (`Application(..., auto_load_request_input=True)` with opt-out for raw proxy routes, safe pre-load fallback on non-JSON raw webhook bodies, and reserved-attribute protection preventing client input from spoofing `user`, `auth`, `session`, `is_admin`, etc. via `getattr`/`hasattr`).
  - Added `Router(prefix=..., middleware=...)` constructor configuration (validating dynamic `{...}` segments eagerly and composing router middleware cleanly across `include_router`).
  - Added declarative `HttpException` class defaults (`status_code`, `message`) and the `abort(status_code, message=None, *, headers=None)` helper exported from `swiftpy`, `swiftpy.http`, `swiftpy.http.exceptions`, and `swiftpy.core.exceptions`.
- **Database Migrations (`Blueprint`):**
  - Added `Blueprint.enum(name, values)` compiling PostgreSQL `VARCHAR` columns with named `CHECK` constraints, SQL literal escaping, and enum default validation, plus `Blueprint.medium_text(name)` and `Blueprint.long_text(name)` aliases mapped to PostgreSQL `TEXT`.
  - **PostgreSQL design note:** Column positioning (`after()`) is intentionally not offered on `ColumnDefinition` because PostgreSQL `ALTER TABLE ... ADD COLUMN` appends new columns and does not support positional insertion; `Schema.rename` is similarly omitted from `Schema`.
- **Authentication Token Refresh & Session Revocation (`swiftpy.auth` / `swiftpy.admin`):**
  - Added `JWTIssuer.refresh_token_pair()` with automatic refresh token verification, `TokenBlacklist` checks, atomic Redis `SET ... NX` rotation (`TokenBlacklist.revoke_if_not_revoked()`, `rotate=True` by default), and `TokenRevokedError` (inheriting from both `AuthenticationError` and `JWTError`, HTTP 401) on reuse or revocation.
  - Added `AuthProxy.logout()` and `AuthProxy.logout_all()` on `auth()`, plus `AdminSessionStore.flush()` epoch-based in-memory admin session invalidation.

### Changed
- **Models & Ruff Defaults:** Removed explicit `ClassVar` boilerplate from `app/models/user.py`, `swiftpy/console/stubs/model.stub`, and `swiftpy new` model templates; added per-file `"app/models/**/*.py" = ["RUF012"]` ignore in `pyproject.toml` and scaffolded project templates.
- **Scaffolding (`swiftpy new`) & Config:**
  - Shortened generated `app/http/handler/exceptions.py` to demonstrate declarative `HttpException` subclasses without boilerplate handler registration.
  - Added the `"stderr"` channel to `config/logging.py` and `swiftpy new` logging config templates.
  - Bumped generated `pyproject.toml` dependency floor to `swiftpy-framework>=0.2.0` (`tests/console/test_phase9_cli_remediation.py` updated accordingly).

### Verified
- Added PostgreSQL integration tests in `tests/database/test_sequence_gaps.py` verifying non-transactional `BIGSERIAL` / `GENERATED BY DEFAULT AS IDENTITY` sequence gap behavior after failed unique inserts and rolled-back transactions without data loss.

### Documentation
- Added six dedicated user guides in `documentations/`: `2026-11-20-request-and-responses.md`, `2026-11-20-error-handling.md`, `2026-11-19-application-schemas.md` (`app/schemas/`), `2026-11-19-database-schema-and-blueprint.md`, `2026-11-20-logging.md`, and `2026-11-19-cli-and-testing.md`.
- Updated existing guides (`2026-11-14-installation-quick-start.md`, `2026-11-15-core-application-di-and-config.md`, `2026-11-15-http-routing-middleware-and-exceptions.md`, `2026-11-15-validation-and-form-requests.md`, `2026-11-15-database-query-builder-and-migrations.md`, `2026-11-15-orm-models-and-relationships.md`, `2026-11-15-authentication-and-security.md`, `2026-11-15-ai-subsystem.md`), `README.md`, and `docs/2026-11-14_documentation_plan.md` (linking all 17 sequential guides and replacing nonexistent `StorageFake` references with `VectorStoreFake`).

## [0.1.6] - 2026-11-17

### Added
- **Authentication Proxy (`swiftpy.auth_manager` / `auth()`):**
  - Added Laravel-style `auth()` / `auth(guard)` request-scoped proxy importable via `from swiftpy.auth_manager import auth` in any file and re-exported from `swiftpy.auth`.
  - Added `auth().check() -> bool` returning whether the current request task has an authenticated user.
  - Added `auth().guest() -> bool` returning whether the current request task is unauthenticated.
  - Added `auth().id() -> Any | None` returning the primary key identifier of the authenticated user.
  - Added `auth().user() -> AuthUser | None` returning an entity with all declared `User` model fields present and all `__hidden__` fields strictly excluded. Supports both attribute access (`user.id`, `user.name`, `user.email`, `user.is_admin`) and dict access (`user["id"]`), `dict(user)`, `json.dumps(user)`, and `user.to_dict()`.
  - Added guard-type selection via `auth("jwt")`, `auth("api_key")`, etc., enforcing guard isolation when a specific guard is requested.
  - Added `set_user_model(model, guard=None)` and `current_user_model()` helpers to bind authenticated ORM Model instances into task-scoped Context.
  - Enhanced `CurrentUser` DI container binding with `__getattr__` attribute access support across declared user attributes.
  - Exported `AuthProxy`, `AuthUser`, `auth`, `set_user_model`, and `current_user_model` across `swiftpy.auth_manager`, `swiftpy.auth`, and top-level `swiftpy`.


## [0.1.5] - 2026-11-16

### Fixed
- **CLI (`swiftpy storage:link`):** Fixed `StorageCommand.handle_link` (`swiftpy/console/commands/storage.py`) to compute a relative symlink target (`../storage/app/public` with absolute fallback across drives) and resolve `link_path` without dereferencing an existing `public/storage` symlink (preventing `--force` from deleting target files in `storage/app/public`).

### Changed
- **Scaffolding (`swiftpy new`):**
  - Added `public/storage` to generated `.dockerignore` and `.gitignore` templates (and repository root `.dockerignore`/`.gitignore`) to prevent Windows Docker Desktop BuildKit context failures (`invalid file request public/storage`) when bind-mounting `.:/app`.
  - Updated generated `pyproject.toml` dependency floor to `swiftpy-framework>=0.1.5`.
- **Documentation (`documentations/2026-11-14-installation-quick-start.md`):** Added project upgrade instructions for Dockerized and local virtual environments, including Windows Docker Desktop `public/storage` bind-mount troubleshooting.

## [0.1.4] - 2026-11-16

### Added
- **Password Hashing (`swiftpy.support.hashing` / `Hash`):**
  - Added the Laravel-style `Hash` support class with sync-first class methods (`Hash.make()`, `Hash.check()`, `Hash.needs_rehash()`) and non-blocking async methods (`Hash.make_async()`, `Hash.check_async()` via `asyncio.to_thread`).
  - Added convenience helpers `hash_password()`, `verify_password()`, `hash_password_async()`, and `verify_password_async()` exported from `swiftpy`, `swiftpy.auth`, `swiftpy.support`, and `swiftpy.helpers`.
  - Standardized bcrypt secret preparation in `prepare_bcrypt_secret()` (shared with `ApiKeyGuard`) to preserve raw UTF-8 `$2b$` compatibility up to 72 bytes and SHA-256 pre-hash secrets exceeding 72 bytes.
  - Added configurable `auth.hash.rounds` (`BCRYPT_ROUNDS`, default `12`) in `config/auth.py` and `swiftpy new` config templates, and registered `Hash` as a singleton in `AuthServiceProvider`.

### Changed
- **Scaffolding (`swiftpy new`):** Updated generated `pyproject.toml` dependency floor to `swiftpy-framework>=0.1.4`, updated generated `config/auth.py` and `app/providers/auth_service_provider.py` with bcrypt rounds config and `Hash` singleton binding, and updated `documentations/2026-11-14-installation-quick-start.md`.
- **Documentation (`documentations/2026-11-14-installation-quick-start.md`):** Updated Track 2 scaffolding instructions to use `uvx` or an isolated virtual environment (with `python -m swiftpy.console.cli` fallback) so global/user site-packages are not polluted and Windows `Scripts` `PATH` errors are avoided.

## [0.1.3] - 2026-11-16

### Changed
- **Scaffolding (`swiftpy new`):**
  - Updated generated `main.py` with a root `GET /` handler returning JSON status alongside `register_exception_handlers(app)` and `/api` routing.
  - Added `DB_HOST: postgres` and `REDIS_HOST: redis` under the `app` service in generated `docker-compose.yml` so containerized runs connect to Compose services automatically without modifying `.env`.
  - Updated generated `pyproject.toml` dependency floor to `swiftpy-framework>=0.1.3`.
- **Documentation (`documentations/2026-11-14-installation-quick-start.md`):** Reorganized quick start into clear tracks: minimal app without scaffolding first, followed by scaffolded setup with separate fully Dockerized and Docker-free instructions.

## [0.1.2] - 2026-11-16

### Added
- **CLI (`swiftpy -v` / `swiftpy --version`):** Added `-v` and `--version` flags to `CLI` reporting the installed `swiftpy-framework` version (with `pyproject.toml` fallback).

### Changed
- **Scaffolding (`swiftpy new`):**
  - Removed hardcoded fallback database names, users, and passwords from generated `docker-compose.yml` so `POSTGRES_DB`, `POSTGRES_USER`, `POSTGRES_PASSWORD`, and `pg_isready` `healthcheck` directly reference `${DB_DATABASE}`, `${DB_USERNAME}`, and `${DB_PASSWORD}` from `.env`.
  - Added top-level `name: <project_name>` to generated `docker-compose.yml` and initialized `DB_DATABASE=<project_name>` in generated `.env`, `.env.example`, and `config/database.py`.
  - Updated generated `pyproject.toml` dependency floor to `swiftpy-framework>=0.1.2`.

## [0.1.1] - 2026-11-15

### Fixed
- **CLI (`swiftpy start`):** Added `ensure_project_in_sys_path()` in `swiftpy.console.loader` and invoked it in `StartCommand.handle()` so `Path.cwd()` is placed at `sys.path[0]` before launching Uvicorn. Fixes `Error loading ASGI app. Could not import module "main".` when running `swiftpy start`, `swiftpy start --reload`, or `swiftpy start --workers <N>` from a wheel-installed `swiftpy` console entrypoint.
- **Scaffolding (`swiftpy new`):** Updated generated `pyproject.toml` dependency floor to `swiftpy-framework>=0.1.1`.

### Audit Remediation & Approved Breaking Changes (`G-1`–`G-16`)
- **Packaging, Core, & HTTP (`G-1`, `G-2`, `G-16`):**
  - **Policy Update (`G-1`):** `swiftpy/ai` (LLM clients, embeddings, vector stores, RAG pipelines, agents, tools, prompts, and observability) is fully implemented and included in the main `swiftpy-framework` v0.1.0 wheel (superseding the earlier `P10-L7` wheel exclusion); `swiftpy/__init__.py` uses PEP 562 lazy exports so lightweight imports do not pull heavy optional submodules eagerly, and `swiftpy.testing` remains documented as a dev-only test utility.
  - **Breaking (`G-2`):** `config/app.py` defaults `app.debug` (`APP_DEBUG`) to `False`, and explicit `Application(**kwargs)` overrides always take precedence over environment/cache defaults.
  - **Breaking (`G-16`):** Removed dead unbootstrapped `RouteCache` (`swiftpy cache:build` precompiles `config.json` and `prompts.json`), enabled automatic JSON serialization when route handlers return `dict` or `list` values, and preserved `.gitignore` exclusion of `/docs/` and `AGENTS.md`.
- **Security, Starter App, Admin, & WebSockets (`G-3`, `G-4`, `P1-S1`–`P1-S5`, `P2-*`, `P3-A1`):**
  - Removed unauthenticated `/benchmarks/token`, gated benchmark routes behind `APP_ENABLE_BENCHMARKS` (`app/http/benchmarks.py` relocated to `tests/benchmarks.py`), and hardened starter app auth/token handling.
  - **Breaking (`G-3`):** `CORSMiddleware` fails closed when combining wildcard `"*"` with `allow_credentials=True` (`ConfigurationError`), `CORS_ALLOW_CREDENTIALS` uses strict boolean parsing, and Redis DB defaults align with `.env.example`.
  - **Breaking (`G-4`):** Production `AdminAuthenticator` rejects default `"admin123"` credentials and missing/short secrets, enforces `is_admin` and non-empty `session_id`, requires `POST` + CSRF validation on logout, bounds revoked sessions, and escapes `OR` search filters.
  - Isolated nested `Container.scope()` and `CurrentUser`, ensured `StreamingResponse` closes inside request context and stops on `HEAD`, prevented `OPTIONS` 500 on braced paths, and hardened WebSocket `urlsplit` origin parsing and distributed broadcast error handling.
- **Database, ORM, & Migrations (`G-6`, `P4-*`):**
  - Hardened `having()`, `where_null()`, and `select_raw()` against invalid/injected SQL identifiers, fixed `on_commit` ordering after transaction close, fixed ORM `create()` defaults, JSON list persistence, custom `__primary_key__`, dirty-hook updates, and `BelongsToMany` transaction propagation.
- **Queue, Cache, & Events (`G-5`, `P5-*`):**
  - **Breaking (`G-5`):** Queue and `RedisEventBus` HMAC signing require explicit `>= 32`-byte `APP_KEY` and reject `"tests"` / `test*` job namespaces by default (use explicit `Job.allow_job_class(...)` or configured trusted namespaces).
  - Fixed `_REAP_LEASES_LUA` signature & empty `args=[]` preservation, DLQ list capping (`failed_max_size`), worker concurrency/cancellation/shutdown cleanup, `MemoryDriver` bounded LRU sweeping, single-flight `RedisDriver.remember`, and `EventDispatcher` `**kwargs` + `forget()`.
- **Filesystem, Mail, & Validation (`G-7`, `G-8`, `G-9`, `P6-*`):**
  - **Breaking (`G-7`):** Enforced upload `Sequence` & magic-byte validation, raised on S3 listing HTTP failures, required signing keys for local temporary URLs, and enforced symlink containment.
  - **Breaking (`G-8`):** Propagated `SendQueuedMailableJob` exceptions to worker DLQ handling, enforced mailable allowlists, and standardized sandboxed Jinja2 mail templates on the `views/` root (`MailTemplateRenderer(template_dir="views")`).
  - **Breaking (`G-9`):** Hardened `FormRequest` dynamic `rules()` / `messages()` / multipart / `SAVEPOINT` / `regex:` handling with strict schema failure reporting and canonical coercion ordering.
- **AI, Vector Stores, RAG, Agents, Tools, & Prompts (`G-10`–`G-15`, `P7-*`, `P8-*`):**
  - **Breaking (`G-10`–`G-15`):** Enforced fail-closed missing `OPENAI_API_KEY` in `EmbeddingsClient`, longest-prefix model pricing, split UTF-8 SSE decoding, LanceDB merge/append upsert and safe delete filters, Pinecone SSRF validation, `AI.vectorstore("pgvector")`, `<= 63`-byte PostgreSQL HNSW index names, per-item RAG ingest validation + reranker ordering, strict `BaseAgent` tool/budget enforcement, session locks, strict `BaseTool` nested schema / `WebSearchTool` checks, and `base_dir`-scoped `PromptLoader` compiled caches.
- **Testing, CLI, CI/CD, & Hygiene (`P9-*`, `P10-*`):**
  - Aligned `TestClient` query/non-ASCII/`Set-Cookie`/lifespan parity; updated `swiftpy new` scaffolding (`Dockerfile`, `storage:link`, `WelcomeEmail`) and `swiftpy queue:failed`/`retry`/`flush` (`--app`, resource cleanup, bounded limits); added `--timeout-method=thread` reliability, SHA-pinned CI/publish GitHub Actions, isolated clean-venv wheel smoke gate, `${VAR:?}` Docker Compose secrets, `pip-audit`, zero `# type: ignore` comments & zero inline imports across `swiftpy/` and `tests/`, and updated `README.md` + `tests/docs/test_readme_examples.py`.

### Phase 1 – Shared Foundations
- **P1-F1 (Security / Database):** Consolidated SQL identifier validation into `swiftpy.database.identifiers` (`validate_identifier`, `validate_column_identifier`, `quote_identifier`) using `re.fullmatch` and enforcing PostgreSQL's 63-character limit (`MAX_IDENTIFIER_LENGTH = 63`). Rejected trailing newlines (`"users\n"`), whitespace, and wildcards (`"*"`) in `WHERE`, `JOIN`, `ORDER BY`, `INSERT`, and `UPDATE` column identifiers across `QueryBuilder`, migrations (`Blueprint`, `Schema`, `Migrator`), validation rules (`UniqueRule`, `ExistsRule`), and `ApiKeyGuard`.
- **P1-F2 (Support / ORM):** Extracted `snake_case` and `pluralize` into `swiftpy.support.strings` (re-exported from `swiftpy.helpers` and `swiftpy.helpers.helper` for backward compatibility) to eliminate circular import coupling with the ORM.
  - **Breaking:** Fixed acronym handling in `snake_case` so consecutive uppercase prefixes stay grouped (`snake_case("APIKey") == "api_key"`, `snake_case("HTTPServer") == "http_server"`). Models with acronym class names that do not declare an explicit `__table__` now infer pluralized snake_case table names accordingly (e.g. `APIKey` infers `api_keys` instead of `a_p_i_keys`). Set `__table__` explicitly on models that need the legacy table name.
- **P1-F3 (Support / Redis Config):** Added `swiftpy.support.redis_config` (`build_redis_url`, `resolve_redis_params`) to resolve Redis connection settings exclusively from `Config` with RFC-compliant URL percent-encoding (`urllib.parse.quote`) for passwords and usernames, while preserving subsystem-specific database overrides (`REDIS_QUEUE_DB`, `REDIS_CACHE_DB`, `REDIS_EVENTS_DB`).

### Phase 2 – Security Blockers
- **P2-A1 (Security / Auth – JWT Secret Enforcement):**
  - **Breaking:** `JWTIssuer` now requires an explicit `secret` of at least 32 bytes for symmetric algorithms (`HS256`) or a valid key pair for `RS256`, raising `ConfigurationError` otherwise. Removed the hardcoded fallback secret from `config/auth.py`. In non-debug mode (`APP_DEBUG=false`), `app.boot()` (when the default guard is `jwt`) and `JWTIssuer.from_config()` fail fast with `ConfigurationError` when `JWT_SECRET` is unset; in debug mode, an ephemeral per-call random secret is generated (cached per application via the container singleton) with a security warning.
  - Wired `issuer`, `audience`, and `leeway` into `config/auth.py` and `JWTIssuer.from_config()`.
- **P2-A2 (Security / Auth – API Key Guard Redesign):**
  - **Breaking:** Redesigned API keys around a `<prefix>.<secret>` format (`generate_api_key`, `hash_api_key`, `verify_api_key_hash`) backed by a single indexed `WHERE "<prefix_column>" = $1 LIMIT 1` lookup and constant-time HMAC-SHA256 verification with `AUTH_KEY_PEPPER` (requiring at least 32 bytes; in non-debug mode, `app.boot()` and `get_server_pepper()` fail fast with `ConfigurationError` when `AUTH_KEY_PEPPER` is unset or shorter than 32 bytes). Legacy unsegmented API keys without a `<prefix>.<secret>` separator are rejected upfront with `InvalidApiKeyError` (HTTP 401), and the full-table scan fallback has been removed. Existing unsegmented keys must be re-issued using `swiftpy make:api-key`.
  - Legacy `$2...` bcrypt hashes on prefix-matched rows are verified inside `loop.run_in_executor` so the asyncio event loop is never blocked.
  - Added `ApiKeyGuard.from_config()`, active transaction connection reuse via `get_active_connection()`, stripping of `key_hash`/`secret`/`password` fields from `request.state["user"]` and `Context`, `swiftpy make:api-key` CLI command, and `migration.api_keys.stub`.
- **P2-A3 (Security / Auth – Token Revocation Hardening):**
  - **Breaking:** Removed `JWTIssuer.decode_unverified()`. `TokenBlacklist.revoke_token()` now requires signature verification (accepting an explicit `issuer`, a constructor-injected `JWTIssuer`, or resolving `JWTIssuer` from the container) and rejects unverified or tampered tokens before writing to Redis.
  - Fixed `issue_token_pair()` so custom access-token `claims` are no longer copied onto the refresh token and header `typ` matches the token type (`"access"` / `"refresh"`).
  - Updated `TokenBlacklist` to resolve Redis settings via `swiftpy.support.redis_config.resolve_redis_params` and validate finite numeric `exp` claims.
- **P2-A4 (Security / Auth – Generic Auth Error Messages):**
  - **Breaking:** Client-facing `JWTGuard`, `ApiKeyGuard`, and `TokenRevokedError` HTTP 401 responses now return generic messages (`"Invalid or expired token"` / `"Invalid API key"`) without leaking expected `iss`/`aud` values, revocation timestamps, or raw error internals. Backend Redis/DB outages raise `AuthenticationServiceUnavailableError("Authentication service unavailable")` (HTTP 503) while logging details server-side via `logger.warning` / `logger.exception` without raw tokens.
- **P2-A5 (Security / Auth – JWT Hardening & Tidy-Up):**
  - **Breaking:** `JWTIssuer.issue_token()` now raises `ValueError` if `claims` attempts to override any reserved claim (`sub`, `exp`, `iat`, `jti`, `type`, `typ`, `nbf`, `iss`, `aud`). Algorithm validation enforces exact case matching (`"hs256"` is rejected while all case variants of `"none"` remain forbidden).
  - Enforced future `iat` and `nbf` validation with configurable `leeway` (seconds), rejected boolean (`True`/`False`) and non-finite (`NaN`, `Infinity`) timestamps, added `aud` list support, treated `expires_in=0` explicitly, validated `expires_at` column types in `ApiKeyGuard`, and removed inline imports across `swiftpy/auth/`.
- **P2-CLI1 (Security / CLI – `make:*` Path Containment & Identifier Validation):**
  - Hardened `swiftpy make:*` commands (`make:model`, `make:migration`, `make:service`, `make:request`, `make:resource`, `make:repository`, `make:schema`, `make:api-key`) against path traversal, absolute paths, symlink escapes (`Path.resolve().is_relative_to(...)`), invalid Python identifier segments, and invalid SQL table identifiers (`validate_identifier`).

### Phase 3 – Database Correctness and Safety
- **P3-D1 (Database / ORM – Non-Mutating Terminal Query Methods):**
  - Added `QueryBuilder.clone()` and `ModelQueryBuilder.clone()`.
  - `count()`, `sum()`, `avg()`, `min()`, `max()`, `exists()`, and `first()` now execute on a cloned builder so calling terminal methods never mutates `_columns`, `_limit`, or `_order_column` on a shared `QueryBuilder` or `ModelQueryBuilder` instance.
  - Cleared `ORDER BY` on aggregate and `EXISTS` subqueries so PostgreSQL never raises `GroupingError` when `.order_by()` was chained prior to `.count()`, `.exists()`, or aggregate helpers.
  - Added `.exists()` on `QueryBuilder`, `ModelQueryBuilder`, and `RelationshipQueryBuilder` (emitting `SELECT EXISTS(SELECT 1 FROM ... LIMIT 1)`), and added `.sum()`, `.avg()`, `.min()`, and `.max()` delegating methods on `ModelQueryBuilder`.
- **P3-D2 (Database / ORM – Arbitrary Primary Keys & Single-Query `RETURNING` Hydration):**
  - Added `QueryBuilder.insert_returning(data, *, returning=None) -> dict[str, Any]` and updated `QueryBuilder.insert(data, *, returning=None)` to support custom primary key columns while preserving `int` return values for default `id` callers.
  - `Model.create()` and `Model.save()` (on insert) now hydrate directly from `INSERT ... RETURNING *` in **1 query** instead of issuing a second `SELECT` via `cls.find()`, supporting `int`, `UUID`, and custom string primary keys (`__primary_key__ = "code"`), as well as caller-supplied primary keys on new instances.
  - Added `PrimaryKeyError`: `Model.save()` on an existing model with `pk is None` raises `PrimaryKeyError`, and declaring a composite or non-string `__primary_key__` on a `Model` subclass raises `PrimaryKeyError` at class definition time.
- **P3-D3 (Database / ORM – Unguarded Mass-Write Protection & Valid SQL Compilation):**
  - **Breaking:** `QueryBuilder.update()`, `QueryBuilder.delete()`, `ModelQueryBuilder.update()`, and `ModelQueryBuilder.delete()` now raise `QueryError` when invoked without any `WHERE` clause unless `.allow_all()` is explicitly chained first.
  - `insert({})` and `update({})` now raise `QueryError` instead of emitting invalid empty SQL.
  - `WHERE col IN []` now compiles to `FALSE` and `WHERE col NOT IN []` compiles to `TRUE` instead of invalid `IN ()`; passing a non-list/non-`QueryBuilder` to `IN`/`NOT IN` raises `QueryError`.
  - Passing `None` with comparison/pattern/set operators (`<`, `>`, `<=`, `>=`, `LIKE`, `ILIKE`, `IN`, `NOT IN`) raises `QueryError`.
  - Added `escape_like()`, `where_in()`, `where_not_in()`, `where_like()`, and `where_ilike()` (emitting `ESCAPE '\'` and escaping `%`, `_`, and `\` in literal patterns).
- **P3-D4 (Database / Validation – Transaction Ownership, Serialization & Connection Reuse):**
  - Wrapped active transaction connections in `TransactionConnection` with a `closed` state flag (`TransactionClosedError` raised if a child task attempts to use a transaction connection after the `transaction()` block exits) and a per-transaction `asyncio.Lock` so concurrent queries inside a single transaction serialize safely instead of raising `asyncpg.InterfaceError`.
  - Reset `_active_connection` via `ContextVar.reset(token)` on transaction exit.
  - Wired `UniqueRule` and `ExistsRule` (`requires_db = True`) to check `get_active_connection()` before acquiring from `DatabasePool`, preventing pool exhaustion (`max_size=1` deadlock) and allowing validation rules to see uncommitted rows inside an active transaction.
  - Updated `Validator.validate()` to run field/rule validation sequentially when a transaction is active in the task context.
- **P3-D5 (Database – Connection Pool Configuration, SSL Modes & Safe Shutdown):**
  - **Breaking (Defaults):** Lowered default `database.pool.max_size` from `50` to `20` (matching `.env.example`), and enforced non-empty database passwords in production/non-debug mode (`ConfigurationError` raised when `DB_PASSWORD` is empty outside debug mode; warning logged in debug mode).
  - Guarded `DatabasePool.init()` with an `asyncio.Lock` so concurrent initialization calls are idempotent and create only one underlying `asyncpg` pool.
  - Added `_build_ssl_context()` supporting `ssl` modes `disable`, `require`, `verify-ca`, and `verify-full` plus `ssl_ca_file` (`DB_SSL_CA_FILE`), mapping boolean `True` / `"true"` to `require` with a warning for backward compatibility.
  - Wired `database.timeouts.statement` (`server_settings={"statement_timeout": ...}`) and `database.pool.command_timeout` into `asyncpg.create_pool()`, and updated `DatabasePool.close(timeout=5.0)` to fall back to `pool.terminate()` on timeout so shutdown never hangs on in-flight connections.
- **P3-D6 (Database / Migrations / CLI – Schema Validation, `raw()` Defaults, Checksum Drift & Production Guard):**
  - **Breaking:** Whitelisted allowed `Blueprint` / `ColumnDefinition` column types (`ALLOWED_COLUMN_TYPES`), rejecting unknown types and out-of-range `length` (`1..10_485_760`), `precision` (`1..1000`), and `scale` (`0..precision`) with `ValueError`. Enforced the 63-character identifier limit across all generated constraint and index names (`idx_`, `uq_`, `pk_`, `fk_`).
  - Added explicit `raw(sql)` (`DefaultRaw`) helper for SQL default expressions (`table.timestamp("created_at").default(raw("now()"))`); legacy magic SQL strings in `.default("NOW()")` continue to work with a `DeprecationWarning`.
  - `Migrator` now stores a SHA-256 `checksum` per applied migration, raises `RuntimeError` on checksum drift or out-of-order unapplied migrations, and validates `step >= 1` / `steps >= 1`.
  - **Breaking (CLI):** `swiftpy migrate`, `swiftpy migrate:rollback`, and the new `swiftpy migrate:reset` command now refuse to run when `APP_ENV=production` unless `--force` is passed, and exit with code `1` when `--step < 1`.

### Phase 4 – HTTP Correctness
- **P4-H1 (HTTP – `Response` Body Encoding, Multi-Header `Set-Cookie` & CRLF Injection Prevention):**
  - Added `ResponseHeaders(MutableMapping[str, str])` preserving multi-value headers (`Set-Cookie`) via `.add()`, `.getlist()`, and `.raw_items()` alongside `Response.set_cookie()`.
  - Rejected `\r`, `\n`, and `\x00` in header names and values with `ValueError`.
  - Encoded `str` bodies as UTF-8, defaulted `Content-Type: text/plain; charset=utf-8` for `str` bodies when unset, and set `Content-Length` automatically for non-streaming responses (except `1xx`, `204`, `304`).
- **P4-H2 (HTTP / ORM – JSON Encoding & `Model.__hidden__`):**
  - Added `encode_json()` (`allow_nan=False`) supporting `datetime`/`date`/`time` (ISO-8601), `UUID` (`str`), `Decimal` (`str`), `Enum` (`.value`), and objects with `.to_dict()`, while rejecting `bytes` and `NaN`/`Infinity`.
  - Added `Model.__hidden__: ClassVar[set[str] | list[str] | tuple[str, ...]] = ()` and updated `Model.to_dict()` to omit `__hidden__` fields and relations while preserving raw Python types on `.to_dict()`.
- **P4-H3 (HTTP – Router Precedence, Regex Escaping, Strict Path Coercion, WebSocket Isolation & Auto `HEAD`/`OPTIONS`):**
  - **Breaking:** Static route segments now take precedence over dynamic `{param}` segments regardless of registration order (`(num_dynamic, segment_kinds, -static_chars, order)`), and registering a duplicate `(method, normalized_path)` raises `RouteRegistrationError(ConfigurationError, TypeError)`.
  - **Breaking:** Path parameter coercion failures now raise `PathParamCoercionError(ValidationError)` (HTTP 422 instead of 400). Boolean path parameters strictly accept `true/false/1/0/yes/no` (case-insensitive) and float path parameters reject `NaN`/`Infinity`.
  - Escaped literal path segments with `re.escape` so `/v1.0/users` does not match `/v1X0/users`, indexed routes by HTTP method, isolated `WEBSOCKET` routes to `match_websocket()`, and added automatic `HEAD` fallback to `GET` (preserving `Content-Length` with an empty body) and automatic `OPTIONS` (`204 No Content` with `Allow` header).
- **P4-H4 (HTTP / DI – Handler Parameter Injection & Registration-Time Signature Caching):**
  - **Breaking:** Removed duck-typing on `.schema`/`.rules` and removed the fallback that injected `Request` into an untyped first parameter; only `issubclass(ann, FormRequest)` is treated as a body validator and only `issubclass(ann, Request)` injects `Request`. Untyped or unsatisfiable parameters without defaults now raise `RouteRegistrationError` at route registration time naming both the handler and the parameter.
  - Added container DI resolution (`Container.can_resolve` + `app.container.resolve`) for handler parameters (including `CurrentUser` and registered services) and cached `inspect.signature` and `get_type_hints` once at registration time (zero `inspect.signature` calls per request).
- **P4-H5 (HTTP – Request Body Size Limits, Disconnect Handling, Header `getlist` & Cached Query Params):**
  - Enforced `max_body_size` (default `2 MiB`, configurable on `Application` and per-route) both via `Content-Length` pre-check and during chunk streaming, raising `PayloadTooLargeError` (HTTP 413).
  - Handled `{"type": "http.disconnect"}` mid-stream by raising `ClientDisconnect` and aborting cleanly without running the handler or logging a 500 error.
  - Added `RequestHeaders` (decoded as `latin-1`, cached once, supporting `.getlist(name)` and last-wins dict access), cached `query_params` and `query_param_list` (UTF-8 with replacement), moved `parse_qs` import to module top, and mapped direct `await request.json()` syntax/encoding/recursion errors to `HttpException(status_code=400)`.
- **P4-H6 (HTTP / Core – Exception Handler Hardening, Production Debug Guard & Built-In Security Middleware):**
  - **Breaking:** `Application(debug=True)` now raises `ConfigurationError` when `APP_ENV=production`.
  - Removed duck-typing on `.errors` in `ExceptionHandler` (only `ValidationError` and `ValidationException` produce 422), selected custom exception handlers by MRO specificity, logged 4xx `HttpException` at `INFO` and 5xx at `ERROR` without request/response bodies, and ran global middleware around `_dispatch_http` so global middleware post-processes 200, 404, 405, 422, and 500 responses.
  - Added `SecurityHeadersMiddleware` (`SecurityHeaders`), `RequestIdMiddleware` (`RequestId`, validating `[A-Za-z0-9._-]{1,128}` and binding `request_id` into `Context`), and `CORSMiddleware` (`CORS`, backed by `config/cors.py` with deny-all defaults and rejecting `allow_origins=["*"]` with `allow_credentials=True`).

### Phase 5 – Lifecycle, Container, and Config
- **P5-C1 (Core – Async Startup/Shutdown Lifecycle & Lifespan Integration):**
  - Added optional `async def startup(self) -> None` and `async def shutdown(self) -> None` hooks to `ServiceProvider` (default no-ops).
  - Added `FrameworkServiceProvider` registered first on `Application`: initializes `DatabasePool` on `startup()` when database config is present, and on `shutdown()` closes active WebSocket connections with code `1001` (`Going Away`), stops and closes `RedisEventBus`, closes Redis clients (`Cache`, `QueueDispatcher`, `TokenBlacklist`), and closes `DatabasePool`.
  - Updated ASGI `lifespan` handling in `Application` (`startup()` runs providers in registration order and rolls back already-started providers in reverse order on failure before sending `lifespan.startup.failed`; `shutdown()` runs providers in reverse order, catching/logging individual errors, before sending `lifespan.shutdown.complete`).
  - Added `startup()`, `shutdown()`, and `async with TestClient(app)` lifespan context manager support to `TestClient`.
- **P5-C2 (Core – Container Rebind Invalidation, Scoped Disposal & Child-Task Isolation):**
  - **Breaking:** Calling `Container.bind()`, `Container.singleton()`, or `Container.scoped()` now invalidates any cached singleton or current-task scoped instance for that interface (Decision `D-7`).
  - **Breaking:** `Scope.SCOPED` instances cached in `Context` are now keyed to the current `asyncio.Task` and are no longer inherited by child tasks spawned via `asyncio.create_task` or `asyncio.gather` (each child task resolves its own scoped instances).
  - Cached `None` singleton results via a sentinel so `None`-returning singleton factories execute only once.
  - Wrapped `NameError`/`TypeError`/`ValueError` from `get_type_hints()` and `inspect.signature()` in `ResolutionError` naming the target class/callable.
  - Added `await container.aclose_scoped()` and `async with container.scope():` disposing scoped instances implementing `aclose()`, `__aexit__()`, `close()`, or `__exit__()` in reverse creation order at the end of every HTTP/WebSocket request scope.
- **P5-C3 (Auth – Guard Dispatch by Registered Name & Lazy `CurrentUser` Resolution):**
  - `AuthManager.authenticate()` now dispatches to the guard instance registered for the configured name (`g.authenticate(request)`) instead of bypassing custom guards via hardcoded `require_jwt` / `require_api_key` calls; `"jwt"` and `"api_key"` are registered as default guard factories and `AuthManager.extend(name, creator)` invalidates any cached guard instance for `name`.
  - `CurrentUser` resolved from the container before authentication runs is no longer cached as an unauthenticated instance in scope and syncs lazily from `Context` on attribute access.
  - Enforced canonical base64url verification in `_base64url_decode` (`swiftpy.auth.jwt_issuer`) to reject non-zero padding bits in tampered JWT signatures.
- **P5-C4 (Core – Instance-Scoped Singletons & Container-Resolved Helpers):**
  - **Breaking:** `Config`, `WebSocketManager`, `EventDispatcher`, `QueueDispatcher`, and `RedisEventBus` are now created and owned per `Application` / `Container` instance rather than shared via process-global class attributes. `get_instance()` resolves from the active `Container` when bound. `Config.__init__` no longer overwrites `Config._instance`.
  - **Breaking:** `helpers.dispatcher()`, `helpers.queue()`, `helpers.cache()`, and `helpers.websocket_manager()` now raise `BindingNotFoundError` (`ResolutionError`) when the corresponding service is not registered in the active container instead of auto-wiring a new leaked instance per call.
  - Added `snapshot_model_registry()` and `restore_model_registry()` in `swiftpy.database.orm.registry` to isolate process-global ORM class metadata across tests.
- **P5-C5 (Core – Config Typed Coercion, Strict File Loading & Deep-Copy Accessors):**
  - **Breaking:** `Config` environment variable merging now coerces `bool`, `int`, and `float` values only when the target key has an existing typed default (or is a known boolean flag like `app.debug`), preserving string values such as `APP__SECRET="0012345678"` without stripping leading zeros (Decision `D-8`).
  - **Breaking:** `Config.load()` now defaults to `strict=True` and raises `ConfigurationError` when a configuration file in `config_dir` fails to load or defines a non-dict `CONFIG` (pass `strict=False` for lenient CLI tooling).
  - Ignored malformed environment variable keys with empty path segments (`__WEIRD__KEY`, `APP____EMPTY`, `TRAILING__`), updated `Config.get()` to distinguish missing keys from explicit `None` values via a sentinel, updated `Config.all()` and `Config.__init__()` to deep-copy dictionaries, and replaced direct `os.getenv` reads in `RedisEventBus` and `QueueDispatcher` with `Config` / `resolve_redis_params`.
- **P5-C6 (Core – Safe Package-Based Provider Discovery):**
  - **Breaking:** `discover_providers()` no longer inserts `app/providers` into `sys.path` (preventing provider files named `queue.py` or `logging.py` from shadowing Python standard library modules) and raises `ConfigurationError` on broken provider modules by default (`strict=True`; pass `strict=False` or `Application(strict_providers=False)` to skip broken providers). Added `project_root` support to `discover_providers()` and `Application`.

### Phase 6 – Queue, Events, and Cache
- **P6-Q1 (Queue – Reliable Queue Consumption):**
  - **Breaking:** Replaced fire-and-forget queue popping with reliable delivery based on list-plus-lease architecture (Decision `D-3`).
  - Active jobs are moved from `queue:<name>` to per-worker processing lists `queue:<name>:processing:<worker_id>` via `LMOVE`/`BLMOVE`, with lease deadlines tracked in sorted set `queue:<name>:leases`.
  - Atomic Lua scripts handle job popping and lease creation (`pop_and_lease`), job acknowledgment (`ack`), and delayed backoff retries (`release`).
  - Added background lease reaper (`reap_expired_leases`) that re-queues expired jobs at the head of the queue preserving attempt counts, and moves jobs exceeding maximum `tries` to the Dead Letter Queue.
  - Jobs cancelled mid-flight re-queue at the head with attempt counts intact.
  - Documented at-least-once queue delivery semantics and idempotency requirements.
- **P6-Q2 (Queue – Poison-Message Handling):**
  - Hardened `Job.deserialize()` to strictly validate envelope field types (`args` as list, `kwargs` as dict, `tries` as int >= 1, `attempts` as int >= 0, `data` as dict) and wrap deserialization/instantiation failures in `JobSerializationError`.
  - Workers catch `JobSerializationError` and malformed payloads, record them in the failed DLQ with failure diagnostics, ack them from processing queues, and continue processing without loop termination.
  - Configured Redis connection readers with `encoding_errors="replace"` and hardened Lua acknowledgment scripts to safely handle non-UTF-8 binary payloads.
- **P6-Q3 (Queue – Trusted Payloads & HMAC Envelope Signing):**
  - **Breaking:** Queue envelopes are signed with HMAC-SHA256 using `app.key` (`APP_KEY`). Verification is performed using `hmac.compare_digest` **before** any class or module is imported via `importlib.import_module()`.
  - Added `set_app_key()`, `get_app_key()`, and key rotation support via `set_previous_keys()` / `get_previous_keys()`.
  - Enforced `_trusted_namespaces` (defaulting to application packages and `swiftpy`) to reject arbitrary module imports even when signing is unconfigured.
- **P6-Q4 (Queue / CLI – Worker Loop Efficiency & CLI Commands):**
  - Converted worker loop to block via Redis `BLMOVE` (honoring `--sleep`), promoted delayed jobs using cached Lua scripts, and restored original signal handlers on worker exit.
  - Added `--concurrency N` support to `QueueWorker` and `swiftpy queue:work` using bounded semaphores and task tracking with done-callbacks per the Task Rule.
  - Enforced queue name validation (`^[A-Za-z0-9_.-]{1,64}$`), added DLQ capping (`failed_max_size`, default 1000), and added CLI commands `swiftpy queue:failed`, `swiftpy queue:retry <id|all>`, and `swiftpy queue:flush`.
- **P6-Q5 (Queue / Database – After-Commit Dispatch):**
  - Added transaction commit hook mechanism: `on_commit(callback)` in `swiftpy.database.transaction` (supported on `TransactionConnection`, `Database`, and module-level).
  - Outermost successful commit triggers callbacks in registration order, inner savepoint commits promote callbacks to parent level, and rollbacks cleanly discard registered callbacks.
  - Added `Job.dispatch(after_commit=True)`: defers pushing the job until the active database transaction successfully commits; drops the job on rollback; falls back to immediate dispatch when no transaction is active.
- **P6-Q6 (Events – Redis Ownership, Event Bus Hardening & Dispatcher Optimization):**
  - Added `owns_pool` flag to `QueueDispatcher`, `RedisDriver`, and `RedisEventBus` so external shared connection pools are never disconnected by consumers that did not create them. Guarded lazy `get_client()` with `asyncio.Lock` across all drivers.
  - Hardened `RedisEventBus`: added done-callback on `_listener_task`, re-raised `CancelledError`, implemented exponential backoff with jitter and rate-limited logging during Redis reconnects, and dispatched incoming messages in bounded tracked background tasks (`max_concurrency`) so slow listeners never stall consumption.
  - Added HMAC-SHA256 message signing to `RedisEventBus` with key rotation support; dropped unsigned or tampered messages.
  - Documented at-most-once pub/sub delivery semantics and local vs. remote payload contracts.
  - Optimized `EventDispatcher`: precompiled invocation strategies at listener registration (eliminating repeated `inspect.signature` during dispatch), indexed exact registrations in O(1) dictionary and wildcards separately, and added `remove_listener` / `forget`.
- **P6-K1 (Cache – Driver Correctness, Atomicity & Memory LRU Eviction):**
  - Hardened `remember()`: on lock timeout, executes the callback directly without caching and logs a warning (never returns `None` silently). Reference-counted `_remember_locks` dictionary so locks are cleaned up immediately when unused.
  - Implemented atomic `increment(key, value=1, ttl=None)` with Lua script setting TTL on initial creation and never extending it on subsequent increments. Implemented atomic `add(key, value, ttl=None)` using `SET ... NX`.
  - Scoped `flush()` using `SCAN` with store prefix and batched `UNLINK` in chunks of 500 keys, scoping default prefixes with `app.name`.
  - Added pluggable `CacheSerializer` interface with default `JsonCacheSerializer` supporting `datetime`, `date`, `time`, `UUID`, `Decimal`, and models with `to_dict()` and `__hidden__`.
  - Added `max_items` LRU eviction and lazy expiry sweeping to `MemoryDriver`, performing `copy.deepcopy` outside the lock to minimize lock contention.
  - Updated `Cache._resolve_driver` to honor `redis_url`, `max_connections`, and `timeout`, sharing connection pools across stores with identical connection configurations.

### Phase 7 – ORM Safety and Typing
- **P7-M1 (ORM – Hidden Attributes & Safe Serialization):**
  - **Breaking:** `Model.__repr__` now outputs `<ClassName pk_name=pk_val!r>` only, preventing accidental credential/token leakage in logs, interactive shells, and exception traces (Decision `D-5`).
  - Added `__hidden__: ClassVar[tuple[str, ...]] = ()` support on `Model`. Fields declared in `__hidden__` are omitted from `to_dict()`, `encode_json()`, and event payloads published on the bus, while remaining accessible as Python attributes on the instance.
  - Added `model.make_visible(*fields)` and `model.make_hidden(*fields)` instance methods to temporarily expose or hide fields in `to_dict()` outputs.
  - Updated `to_dict(include_hidden=False)` to recursively respect `__hidden__` declarations across loaded relationships.
- **P7-M2 (ORM – Mass Assignment Protection):**
  - **Breaking:** Mass assignment via `Model(...)`, `Model.create(...)`, `Model.fill(...)`, and `ModelQueryBuilder.create(...)` now denies all fields by default unless declared in `__fillable__` or allowed via `__guarded__` (Decision `D-4`). To opt out of mass assignment protection, models must explicitly declare `__guarded__: ClassVar[list[str]] = []`.
  - Added `MassAssignmentError(ValueError)`. Attributes starting with `_` (e.g. `_exists`, `_original`) and undeclared attribute keys passed to `__init__`, `create()`, or `fill()` raise `MassAssignmentError`.
  - Added `Model.force_fill(attributes)` and `Model.force_create(**attributes)` to explicitly bypass mass assignment checks for trusted internal code.
  - Added `Model._hydrate(row)` to instantiate models directly from trusted database rows without mass-assignment validation overhead.
- **P7-M3 (ORM – Defaults and Dirty Tracking):**
  - Implemented `Field(default=..., default_factory=..., primary_key=..., nullable=...)` returning `FieldInfo` metadata.
  - Added per-instance deep-copying (`copy.deepcopy`) of mutable class defaults, callables, and `default_factory` callbacks evaluated at instance creation time.
  - Implemented deep-copy snapshotting of `_original` so in-place mutations of mutable types (`dict`, `list`, JSON/JSONB) are detected as dirty.
  - Added `model.is_dirty(*fields)` and `model.get_dirty()`. Partial select models track explicit modifications via `_modified_keys` to ensure unselected columns are never clobbered on update.
  - `model.save()` skips database `UPDATE` and suppresses `.updated` lifecycle events when dirty tracking detects no changes (no-op save).
  - Added `_coerce_db_value` to automatically deserialize PostgreSQL JSON/JSONB string columns into typed Python dictionaries and lists.
- **P7-M4 (ORM – Events and Transaction Ordering):**
  - Refactored model lifecycle dispatch (`_dispatch_lifecycle_event`): `*ing` (before) events (`creating`, `updating`, `deleting`) execute inline and abort database operations if an exception is raised or a listener returns `False`.
  - Deferred `*ed` (after) events (`created`, `updated`, `deleted`) to execute post-commit via `on_commit` when inside an active database transaction.
  - Added `Model.strict_events: ClassVar[bool] = False`. When `strict_events` is False (default), listener exceptions on `*ed` events are logged without turning committed database writes into apparent failures; when True, listener exceptions propagate to the caller.
- **P7-M5 (ORM – Relationships Hardening):**
  - Chunked `IN` queries during eager loading in batches of 1,000 keys (`_chunk_list`) across `HasMany`, `HasOne`, `BelongsTo`, and `BelongsToMany` to prevent hitting database parameter limits.
  - Implemented multi-level nested eager loading (e.g. `with_("books.reviews")`, `with_("author.books.tags")`) issuing exactly 1 query per relation level via recursive relation dependency grouping.
  - Guarded `RelationshipQueryBuilder.__getattr__` against private/dunder attribute lookups to prevent recursion during `copy.copy` or inspection.
  - Added pivot manipulation methods on `BelongsToMany` (`attach(model_or_id, **pivot_extra)`, `detach(model_or_id=None)`, `sync(ids_or_models)`).
  - Added `Model.prevent_lazy_loading: ClassVar[bool] = False`. When enabled, accessing un-eager-loaded relationships raises `LazyLoadingDisabledError`.
  - Enforced symmetric `__eq__` and `__hash__` semantics (`type(self) is type(other)` and identical primary key).
- **P7-M6 (ORM – Public Typing for Models & Relations):**
  - Added descriptor protocol (`@overload def __get__(...)`) to `Relation` and `RelationDescriptor` in `swiftpy/database/orm/relationships.py`, allowing Mypy to recognize relationship properties on model classes.
  - Added `tests/typing/test_orm_typing.py` validating static and runtime contracts for attributes, relationships, dirty tracking, hidden fields, and BelongsToMany operations.
  - Completely resolved the 25 legacy Mypy errors in `tests/orm/test_eager_loading.py`. Mypy now passes with **0 errors across 208 source files** in strict mode.

### Phase 8 – Validation Hardening
- **P8-V1 (Validation – Rule Correctness & Coercion):**
  - Hardened `IntRule` with ASCII-only regex `^[+-]?[0-9]+$` rejecting unicode superscript digits (e.g. `"²"`, `"³"`) and booleans, coercing valid numeric strings into integers.
  - Hardened `FloatRule` to reject `NaN`, `Infinity`, and `-Infinity`, coercing finite numeric strings into floats.
  - Hardened `EmailRule` with tighter RFC-compliant checks (local <= 64, total <= 254, rejecting consecutive dots `..` and leading/trailing dots in local part). Normalizes domain to lowercase and strips whitespace on validation and storage, preserving local part case (or full lowercase when `email:lowercase` is configured).
  - Hardened `UrlRule` enforcing a 2048-character maximum length limit and valid HTTP/HTTPS schemes.
  - Added support for escaping `\|` and `\:` in rule strings (e.g. `regex:^(a\|b)+$`) and list-based rule declarations `["required", "regex:^(a|b)+$"]`. Caught `re.error` so invalid regex patterns return validation errors rather than 500 errors.
  - `BetweenRule` parsing (`between:1`) now raises `ConfigurationError` at parse time when missing the required range boundaries.
  - Hardened `InRule` and `NotInRule` with strict type matching, ensuring boolean values (`True`/`False`) do not match integer `1`/`0` or string `"True"`.
  - Added case-insensitive support for database rules (`unique:table,column,ci` and `UniqueRule(..., case_insensitive=True)`) using `LOWER("{column}") = LOWER($1)`.
  - Database data errors (`asyncpg.DataError`) during `unique` or `exists` evaluation now fail validation gracefully with field errors rather than crashing the request with HTTP 500.
- **P8-V2 (Validation – Engine Optimization & Order Independence):**
  - Precomputed and cached rule invocation metadata and signatures (`(param_count, is_async)`), eliminating per-field `inspect.signature` overhead on every request.
  - Removed `except TypeError` retry fallback in `_run_rule`, ensuring rule implementation bugs propagate cleanly as framework errors instead of being re-executed.
  - Enforced structured 422 `Unprocessable Entity` response with `{"body": ["The request body must be a JSON object."]}` when non-dict payloads (`[]`, `"x"`, `null`, `123`) are sent.
  - Achieved rule order independence for coercion: sorted rule execution so type coercion rules (`IntRule`, `FloatRule`, `BoolRule`, `EmailRule`) run before magnitude and length constraint rules (`MinRule`, `MaxRule`, `BetweenRule`).
- **P8-V3 (Validation – Fail-Closed Validation & DI Resolution):**
  - **Breaking (Security):** `FormRequest.get_rules()` now fails closed with `ConfigurationError` (HTTP 500) if rule instantiation or definition raises `TypeError` or any exception, removing the unsafe fallback that previously returned `{}` and allowed unvalidated requests to execute route handlers (Decision `D-9`).
  - Added parse-once caching (`_cached_parsed_rules`) per `FormRequest` class so static rule definitions are parsed once and reused across requests.
  - Integrated container dependency injection for `FormRequest`: constructors requiring registered services or dependencies are automatically resolved via `container.resolve(ann)`.

### Phase 9 – WebSockets
- **P9-W1 (WebSockets – Handshake Middleware, Origin Checks & Auth):**
  - **Breaking (Security):** Implemented Origin header checks per Decision `D-14`: default is same-origin only (matching the request `Host` header or server host). Configurable via `Application(allowed_origins=[...])` or `websockets.allowed_origins` config; wildcard `*` must be explicit. Disallowed origins are rejected before accept with close code 1008 (`Policy Violation`). Missing Origin headers (CLI / mobile / non-browser clients) remain permitted.
  - Implemented full handshake middleware pipeline running global middleware and route group middleware on a `Request(scope, receive)` **before** `ws.accept()`. If any middleware returns a response with status >= 400 (e.g. `unauthorized(401)`, `forbidden(403)`) or raises `HttpException` / `AuthenticationError`, the connection is closed with code 1008 before route handlers execute.
  - State set on `Request.state` during handshake middleware is automatically transferred to `WebSocketConnection.state`.
  - Added WebSocket handshake support to `JWTGuard` (`require_jwt`) and `ApiKeyGuard` (`require_api_key`), extracting credentials from `Authorization` header, `Sec-WebSocket-Protocol` subprotocols (`["bearer", token]`, `["access_token", token]`, or `["apikey", key]`), or URL query parameters (`?token=...`, `?access_token=...`, `?api_key=...`, `?key=...`) with documented log-leak warnings for query strings.
- **P9-W2 (WebSockets – Connection Lifecycle & Safety Limits):**
  - Added `try/finally` cleanup in `Application.__call__` ensuring `await self.websocket_manager.disconnect(connection)` is always executed on connection completion or termination, and closing active connections with code 1000.
  - If a route handler raises an unhandled exception before `ws.accept()`, the connection is rejected with code 1008 (`Policy Violation`); unhandled exceptions after accept close with code 1011 (`Internal Server Error`).
  - `WebSocketDisconnect` is treated as a standard exit and logged at `DEBUG` level rather than polluting application logs with errors.
  - Added configurable `max_message_size` (default 1 MiB / 1,048,576 bytes) and `idle_timeout` to `WebSocketConnection`. Messages exceeding size limits close with code 1009 (`Message Too Large`); idle timeouts close with code 1000 (`Idle timeout`).
- **P9-W3 (WebSockets – Broadcast Optimization & Resilience):**
  - Optimized `WebSocketManager.broadcast`: JSON dictionary and list payloads are serialized with `json.dumps()` exactly once across all recipients ($O(1)$ serialization overhead instead of $O(N)$).
  - Added `timeout` (default 5.0s) per connection send using `asyncio.wait_for(...)`. A stalled or hung client is cut off after the timeout window and evicted from the manager without delaying broadcast delivery to remaining clients.
  - Implemented bounded concurrency using `asyncio.Semaphore` with configurable `max_concurrency` (default 100).
  - Failed or disconnected clients during broadcast are automatically pruned from active connections and rooms.
  - Added distributed cross-worker broadcast support (`distribute=True`): publishes broadcast payloads via `RedisEventBus` (`"websocket.broadcast"`) for cross-process fanout.

### Phase 10 – Infra, CI, Repo Hygiene, and Documentation
- **P10-I1 (Infra – Multi-Stage Dockerfile & Hardened Docker Compose):**
  - Created `.dockerignore` excluding `.git`, `.venv`, caches, `__pycache__`, `*.pyc`, `.coverage`, `docs/`, and tests from production images.
  - Upgraded `Dockerfile` to a multi-stage build creating a non-root `swiftpy:swiftpy` user (UID/GID 1000) and running `CMD ["swiftpy", "start", "--host", "0.0.0.0", "--port", "8000"]`.
  - Hardened `docker-compose.yml`: bound PostgreSQL and Redis to `127.0.0.1` only, configured `--requirepass` for Redis, added healthchecks, and configured configurable host UID/GID.
- **P10-C1 (CLI – `swiftpy start` Configuration & Options):**
  - **Breaking:** `--reload` now defaults to `False` for production safety (P10-C1). To enable hot-reload during local development, pass `swiftpy start --reload`.
  - Added CLI options: `--host`, `--port`, `--workers`, `--reload`, and `--env-file`.
  - Refuses `--reload` combined with `--workers > 1` with an explanatory error.
  - Added CLI unit tests in `tests/console/test_start.py` verifying argument parsing, config defaults, and uvicorn kwargs.
- **P10-I2 (CI – Pinned GitHub Actions Workflow):**
  - Updated `.github/workflows/ci.yml` with actions pinned by full commit SHA, PostgreSQL 16 and Redis 7 service containers, frozen dependency installation via `uv sync --frozen`, ruff linting, mypy strict type checking, pytest with coverage, and security audit steps (`bandit`, `pip-audit`).
- **P10-R1 (Repo Hygiene – Git Untracking & `.gitignore` Hardening):**
  - Untracked previously committed `.coverage` and `*.pyc` files from the git index (`git rm --cached`).
  - Updated `.gitignore` to explicitly ignore `*.pyc`, `*.pyo`, `*.pyd`, `.coverage`, `.coverage.*`, and `htmlcov/`.
  - Confirmed `docs/`, `AGENTS.md`, and `DEVLOG.md` untracked status in git per Decision `D-12`.
- **P10-L7 (Repo Hygiene – Placeholder API Deprecation & Wheel Exclusion, Superseded by `G-1`):**
  - Earlier placeholder annotations and `[tool.hatch.build.targets.wheel]` `swiftpy/ai` exclusion were subsequently superseded by full `swiftpy/ai` implementation (Phases 11–13) and Decision `G-1` (shipping `swiftpy/ai` inside the main v0.1.0 `swiftpy-framework` wheel).
- **P10-D1 (Documentation – Readme Examples Test Suite & Migration Guide):**
  - Overhauled `README.md` to reflect completion of all 10 architectural phases and 600+ passing tests.
  - Aligned all code examples with actual SwiftPY APIs (`app.middleware`, `app.group`, `JWTGuard`, `CurrentUser`, `Blueprint`, `Job`).
  - Added comprehensive Configuration Reference table and Breaking Changes & Migration Guide documenting Decisions `D-1` through `D-14`.
  - Created `tests/docs/test_readme_examples.py` executing all README code snippets under automated pytest coverage to prevent future documentation drift.

### Phase 11 – AI Native Module (Week 22)
- **P11-T1 (AI / Tools – Tool Calling Abstraction & First-Party Tools):**
  - Added `BaseTool(ABC)`, `FunctionTool` with signature/type-hint introspection, and `@tool` decorator in `swiftpy/ai/tools/base_tool.py`.
  - Implemented `CalculatorTool` with AST-safe expression evaluation and numerical limits, `DateTimeTool` with timezone awareness, and `WebSearchTool` in `swiftpy/ai/tools/first_party.py`.
- **P11-T2 (AI / Tool Loop – Autonomous Multi-Turn Tool Execution):**
  - Added `ToolLoop` in `swiftpy/ai/tools/tool_loop.py` managing multi-turn conversation loops with dual guard limits (`max_iterations`, `max_tool_calls`), parallel tool execution via `asyncio.gather()`, and safe tool exception isolation.
  - Integrated fluent `.tools()` and `.auto_execute_tools()` on `AIClient`.
  - Added OpenAI and Anthropic tool calling wire protocols in `swiftpy/ai/providers/`.

### Phase 12 – Agent System and Admin Panel (Week 23)
- **P12-A1 (AI / Agents – Multi-Turn BaseAgent & Iteration Limits):**
  - Implemented `BaseAgent` (`Agent`) in `swiftpy/ai/agents/base_agent.py` wrapping the autonomous `ToolLoop`, managing memory sessions, enforcing system prompts on every turn, and enforcing iteration limits (`max_iterations`).
  - Implemented `AgentResponse` encapsulating generated content, executed tool calls, tool results, iterations, usage metrics, and model identifier.
  - Added strict boundary enforcement asserting exact iteration count, non-issuance of $(N+1)$th model requests, and memory preservation.
- **P12-A2 (AI / Agents – Memory Persistence Backends & Concurrency Safety):**
  - Implemented `BaseMemoryBackend` and `AgentMemory` in `swiftpy/ai/agents/memory.py` supporting interchangeable persistence backends:
    - `InMemoryMemoryBackend` for tests and local sessions.
    - `RedisMemoryBackend` using atomic `RPUSH`/`LRANGE` list operations and pipeline execution with TTL support, eliminating read-modify-write race conditions.
    - `DatabaseMemoryBackend` using dedicated relational tables (`agent_memories_messages`, `agent_memories_state`) with atomic SQL `INSERT`s and JSON upserts on PostgreSQL.
- **P12-A3 (AI / Agents – Non-Blocking Background Concurrency & Lifecycle Management):**
  - Added `AgentTask` running agents as background `asyncio.Task` instances that never block the server's event loop.
  - Adhered strictly to the Concurrency Task Rule by attaching `_on_done` callbacks that catch and log background task exceptions.
  - Added `AgentTracker` coordinating active background agent tasks, supporting concurrent monitoring and `cancel_all()` for graceful application shutdown.
- **P12-AD1 (Admin – Model Registration & Introspection):**
  - Implemented `AdminSite` and `ModelAdmin` in `swiftpy/admin/registry.py` with `@admin.register(Model)` decorator and automatic model introspection (`FieldMetadata`, `RelationshipMetadata`).
  - Added validation rejecting duplicate model registrations (`ValueError`) and non-Model subclasses (`TypeError`).
  - Introspected all 4 relationship types: `BelongsTo`, `HasMany`, `HasOne`, and `BelongsToMany` (with pivot table reflection).
  - Added automatic eager loading of `BelongsTo` relationships to prevent N+1 queries during list rendering.
  - Added primary key coercion helper `_coerce_pk` mapping URL parameters to declared integer/scalar column types for PostgreSQL compatibility.
- **P12-AD2 (Admin – CRUD Screens & Relationship Dropdowns):**
  - Implemented responsive HTML CRUD views and JSON API endpoints in `swiftpy/admin/views.py`: dashboard, list view with relationship badges, create and edit views with `<select>` foreign key dropdowns for `BelongsTo` relationships, and delete handler.
  - Protected fields filtering: automatically ignores submitted `id`, `created_at`, and `updated_at` fields on create/edit forms.
  - Comprehensive XSS prevention: all dynamic model fields, option values, headers, and representation strings are escaped via `html.escape(..., quote=True)`.
- **P12-AD3 (Admin – Session-Based Authentication & Security Hardening):**
  - Implemented session-based cookie authentication in `swiftpy/admin/auth.py` (`ADMIN_COOKIE_NAME`, `AdminSessionStore`, `AdminAuthenticator`, `AdminUser`, `require_admin`).
  - Strictly isolated admin authentication from the API's JWT and API key guards so admin cookies cannot access API routes and API tokens/keys cannot access admin views.
  - Implemented HMAC-SHA256 signed CSRF token generation and validation bound to admin `session_id`, rejecting mutating POST requests without valid tokens (HTTP 403).
  - Enforced session token verification, signature tampering rejection, payload validation, and expiration enforcement.
  - Disallowed default credentials (`admin`/`admin123`) in production mode (`APP_ENV=production`).

### Phase 13 – Prompt Manager, AI Middleware, Observability, and AI Mocking (Week 24)
- **P13-P1 (AI / Prompts – Prompt Template Loader & Production Caching):**
  - Implemented `PromptLoader` and `load_prompt()` in `swiftpy/ai/prompts/loader.py` loading `prompts/{name}.md` and `prompts/{name}.py` files with positional-only naming safety.
  - Supported `{{ variable }}` interpolation with whitespace tolerance and `KeyError` enforcement on missing placeholders.
  - Added production in-memory caching active when `APP_ENV=production` or `ai.prompts.cache=true`, with zero-delay live reload during development.
  - Integrated fluent `.prompt(name, **variables)` on `AIClient` and facade `AI.prompt()`.
- **P13-M1 (AI / Middleware – Rate Limiting, Token Budgets & Content Moderation):**
  - Implemented `AIMiddlewarePipeline` in `swiftpy/ai/middleware.py` executing pre/post processing layers around LLM providers.
  - `AIRateLimitMiddleware`: per-user sliding window rate limiting extracting identity from `request.extra` or `Context` (`auth.user`), raising `AIRateLimitError` with `retry_after`.
  - `TokenBudgetMiddleware`: daily token consumption and estimated dollar spend enforcement per user or globally, blocking requests with `AIBudgetExceededError`.
  - `ContentModerationMiddleware`: pre-LLM message evaluation against keyword blacklists, regex patterns, or custom async moderation API checks, raising `AIContentModerationError`.
  - Added `.use()` / `.middleware()` on `AIClient` and global `AI.add_middleware()`.
- **P13-O1 (AI / Observability – Telemetry Observer & Multi-Driver Persistence):**
  - Implemented `AIObservabilityManager` in `swiftpy/ai/observability/observer.py` hooking into all LLM `send()` and `stream()` invocations, recording model, provider, tokens, latency, estimated cost, and prompt SHA-256 hash.
  - Implemented `DatabaseObservabilityDriver` in `swiftpy/ai/observability/drivers.py` writing structured rows to the PostgreSQL `ai_observations` table with aggregate SQL analytics.
  - Implemented non-blocking `FileObservabilityDriver` writing JSON lines to `storage/logs/ai.log` via background thread offloading (`asyncio.to_thread`).
  - Implemented `InMemoryObservabilityDriver` for thread-safe ephemeral testing.
  - Extracted centralized token pricing logic into `swiftpy/ai/pricing.py` to prevent circular dependencies.
- **P13-AD1 (Admin – Observability Dashboard & Live Usage Metrics):**
  - Wired live AI observability directly into the admin console with dedicated view `GET {clean_prefix}/ai-usage` and JSON API endpoint.
  - Displayed metric cards (total calls, success/failure breakdown, token volumes, estimated spend, average latency), provider breakdown, model breakdown, and recent 50 observations.
  - Embedded AI Observability quick-status card in the main admin dashboard and added navigation shortcut in the sidebar.
- **P13-F1 (AI / Testing – AIFake Double & Telemetry Assertion Helpers):**
  - Implemented `AIFake` in `swiftpy/testing/fakes/ai_fake.py` intercepting all LLM calls across the application with zero real external API calls made and zero credentials required.
  - Supported string, `LLMResponse`, sequential queue, dictionary/model mapping, and custom callable fixtures, alongside realistic chunk streaming.
  - Exposed assertion helpers: `assert_called()`, `assert_called_once()`, `assert_not_called()`, and detailed mismatch diagnostic `assert_called_with()`.
  - Integrated `AI.fake()` and `AI.restore()` on the `AI` facade, ensuring all faked calls are recorded by the observability system.
- **P13-R1 (AI / Middleware – Distributed Concurrency & Preflight Budget Hardening):**
  - Added atomic Redis Lua sliding-window rate limiting script (`_LUA_SLIDING_WINDOW_RATE_LIMIT`) supporting multi-worker application deployments and preventing burst over-allocation.
  - Added configurable `fail_closed` policy for Redis backend rate limiting and token budgets.
  - Hardened `TokenBudgetMiddleware` with atomic preflight reservation (`mode="hard"`) and automatic reservation rollback on downstream provider failure, eliminating concurrent overspending races.
  - Added simultaneous per-user and global daily spend enforcement.
- **P13-R2 (AI / Testing – Task-Isolated Fake Double & Complete Entry Point Interception):**
  - Refactored `AIFake` to use task-local `ContextVar` stack storage, guaranteeing complete task isolation across concurrent `asyncio.gather()` workers and nested context managers.
  - Intercepted embedding calls across `AI.embed()`, `AI.embed_batch()`, and `EmbeddingsClient.embed_batch()`, recording `FakeEmbeddingCall` telemetry and providing `assert_embedding_called()`.
  - Verified end-to-end interception across all AI entry points: `AIClient.send()`, `AIClient.stream()`, `ToolLoop`, `BaseAgent`, and `RAGPipelineBuilder`.
  - Added network guard verification proving 0 real outbound HTTP calls are made during active fake sessions.
- **P13-R3 (AI / Observability – Resilience, Streaming TTFT, Cancellation & Metadata Redaction):**
  - Added `fail_closed: bool = False` isolation to `AIObservabilityManager` so telemetry driver failures never disrupt user LLM calls.
  - Tracked streaming TTFT (`ttft_ms`), total duration (`duration_ms`), and recorded `status="cancelled"` on stream consumer disconnection.
  - Added automatic redaction of sensitive credentials (`api_key`, `secret`, `password`, `token`, `authorization`) from observation metadata (`sanitize_metadata`).
  - Validated SQL table identifiers in `DatabaseObservabilityDriver` via `validate_identifier`.
  - Added date range (`start_date`, `end_date`), `provider`, `model`, and `status` query filtering and pagination (`page`, `per_page`) across all drivers and `/admin/ai-usage`.
- **P13-R4 (AI / Prompts – Path Traversal Guard & Precedence Hardening):**
  - Added path traversal prevention in `PromptLoader.get_template()` verifying resolved path containment (`is_relative_to`), rejecting directory traversal attempts with `ValueError`.
  - Enforced `.md` template precedence over `.py` files.
  - Supported escaped literal `\\{{ ... \\}}` placeholders and positional-only `(name, /)` signature preventing placeholder parameter collisions.

### Phase 5 – Polish, Harden, and Launch
- **P14-P1 (Performance / Benchmarks – Production Load Optimization & Targets):**
  - Ran full `wrk` benchmark suite against containerized production runtime in Docker with active PostgreSQL and Redis backends.
  - Achieved **6,507.08 req/s** on Simple JSON (`GET /benchmarks/json`), exceeding the 3,000 req/s target by +116.9%.
  - Achieved **1,064.82 req/s** on Authenticated DB Endpoint (`GET /benchmarks/auth-db`), fulfilling the $\ge$ 1,000 req/s requirement.
  - Achieved **~170ms P95 latency** on RAG Pipeline (`GET /benchmarks/rag`), beating the 900ms P95 latency ceiling by 5.3x.
  - Achieved **4,113.83 req/s** on Chunked SSE Streaming Endpoint (`GET /benchmarks/stream`) and **2,938.80 req/s** on Authenticated JWT Endpoint (`GET /benchmarks/auth`).
- **P14-P2 (Core / HTTP – $O(1)$ Static Routing Table):**
  - Implemented $O(1)$ static route hash table lookup (`_static_routes` and `_static_websocket_routes`) in `swiftpy/http/router.py`, indexing parameter-free routes by `(method, normalized_path)`.
  - Completely eliminated linear regular expression compilation and matching on static request paths, slashing per-request dispatch latency to sub-microsecond levels.
  - Added `Router.add_compiled_route(route)` for dynamically compiled routes.
- **P14-P3 (Core / DI – Reflection Caching on Hot Paths):**
  - Added `_inspect_callable_specs(fn)` and `_callable_reflection_cache` in `swiftpy/core/container.py`, caching callable parameter reflection and type hints indefinitely.
  - Eliminated repetitive runtime reflection overhead on controller actions, middleware adapters, and service autowiring under high concurrency.
- **P14-P4 (Auth / Database – Redis Pipelining & In-Memory Token Caching):**
  - Batched Redis token blacklist checks into atomic Redis pipelines (`pipe.exists(...).get(...)`) in `swiftpy/auth/token_blacklist.py`.
  - Added a thread-safe 2-second in-memory TTL cache (`_local_cache`) for non-revoked JWT tokens, immediately purged when tokens are explicitly revoked.
  - Optimized `QueryBuilder` connection pool acquisition with singleton caching in `_connection()` and `_release()`.
- **P14-P5 (CLI / Cache – Precompiled Production Cache Serialization):**
  - Implemented `swiftpy cache:build` and `swiftpy cache:clear` CLI commands.
  - Precompiled routes to `bootstrap/cache/routes.json` via `RouteCache.build(app)`.
  - Precompiled configuration to `bootstrap/cache/config.json` via `Config.dump_cache()`.
  - Precompiled AI prompt templates to `bootstrap/cache/prompts.json` via `PromptLoader.dump_cache()`.
  - Added automatic hydration in production environments (`APP_ENV=production`) completely eliminating cold-start parsing and disk exploration.
