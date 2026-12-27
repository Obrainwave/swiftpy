# Strings & Fluent Strings (`Str`, `Stringable`, `HtmlString`, `e`, `trans_choice`)

## Introduction

SwiftPY includes a comprehensive, zero-dependency string manipulation suite through the stateless `Str` facade, the immutable fluent `Stringable` value object (`Str.of(...)` or `string(...)`), HTML safety helpers (`HtmlString`, `e()`), standalone helpers (`class_basename()`, `re_replace_array()`, `snake_case()`, `pluralize()`, `singularize()`), and count-based translation pluralization (`trans_choice()`, `atrans_choice()`, `__()`).

All primary symbols are exported from `swiftpy.support`, `swiftpy.helpers`, and lazily from top-level `swiftpy`:

```python
from swiftpy import (
    HtmlString,
    Str,
    Stringable,
    __,
    atrans_choice,
    class_basename,
    e,
    pluralize,
    re_replace_array,
    singularize,
    snake_case,
    string,
    trans_choice,
)
```

> **Note on `str` and `swiftpy.str_`:** SwiftPY never shadows Python's built-in `str` type, and `swiftpy.str_` remains bound to the string validation rule factory (`swiftpy.validation.str_`). Use `Str.of("...")` or `string("...")` to construct fluent `Stringable` instances.

---

## Standalone String & HTML Helpers

### Escaping & Trusted HTML (`e`, `HtmlString`)

Use `e()` to escape HTML special characters (including single and double quotes) for safe HTML rendering. When `double_encode=False`, existing valid HTML entities are preserved:

```python
from swiftpy import HtmlString, e

escaped = e("<html>foo</html>")
# "&lt;html&gt;foo&lt;/html&gt;"

preserved = e("&amp; <b> & invalid", double_encode=False)
# "&amp; &lt;b&gt; &amp; invalid"

# Trusted HTML wrapped in HtmlString is emitted unescaped by e() and ViewEngine
safe = Str.of("<strong>SwiftPY</strong>").to_html_string()
assert isinstance(safe, HtmlString)
e(safe)  # "<strong>SwiftPY</strong>"
```

### Class Basenames & Sequential Regex Replacement

```python
from swiftpy import class_basename, re_replace_array

class_basename(r"Foo\Bar\Baz")                   # "Baz"
class_basename("app.models.User")                # "User"

replaced = re_replace_array(
    r":[a-z_]+",
    ["8:30", "9:00"],
    "The event will take place between :start and :end",
)
# "The event will take place between 8:30 and 9:00"
```

---

## Stateless `Str` Facade

### 1. Slicing, Wrapping & Trimming

```python
from swiftpy import Str

Str.after("This is my name", "This is")                 # " my name"
Str.after_last(r"App\Http\Controllers\Controller", "\\") # "Controller"
Str.before("This is my name", "my name")                # "This is "
Str.before_last("This is my name", "is")                # "This "
Str.between("This is my name", "This", "name")          # " is my "
Str.between_first("[a] bc [d]", "[", "]")               # "a"

Str.chop_start("http://laravel.com", ["https://", "http://"])  # "laravel.com"
Str.chop_end("app/Models/User.php", ".php")             # "app/Models/User"
Str.start("this/string", "/")                           # "/this/string"
Str.finish("this/string", "/")                          # "this/string/"
Str.wrap("SwiftPY", '"')                                # '"SwiftPY"'
Str.unwrap('{framework: "SwiftPY"}', "{", "}")          # 'framework: "SwiftPY"'

Str.deduplicate("The   SwiftPY   Framework")            # "The SwiftPY Framework"
Str.trim("\u200b  hello  \ufeff")                       # "hello"
Str.squish("   swiftpy   framework   ")                 # "swiftpy framework"
```

### 2. Predicates, Matching & Replacements

```python
from swiftpy import Str

Str.contains("This is my name", "MY", ignore_case=True)      # True
Str.contains_all("This is my name", ["my", "name"])          # True
Str.doesnt_contain("This is name", "my")                     # True
Str.starts_with("This is my name", ["This", "That"])         # True
Str.ends_with("This is my name", ["name", "foo"])            # True

Str.is_("*.jpg", "photo.JPG", ignore_case=True)              # True
Str.is_ascii("Akeem")                                       # True
Str.is_json('{"first": "John"}')                             # True
Str.is_url("https://example.com", ["http", "https"])         # True
Str.is_ulid("01gd6r360bp37zj17nxb55yv40")                    # True
Str.is_uuid("a0a2a2d2-0b87-4a18-83f2-2529882be2de", version=4)  # True

Str.mask("Akeem@example.com", "*", -15, 3)                  # "Ak***@example.com"
Str.match(r"foo (.*)", "foo bar")                            # "bar"
Str.match_all(r"f(\w*)", "bar fun bar fly")                  # ["un", "ly"]
Str.is_match(r"foo (.*)", "foo bar")                         # True
Str.replace_matches(r"\d", lambda m: f"[{m[0]}]", "123")     # "[1][2][3]"
Str.swap({"Tacos": "Burritos", "great": "fantastic"}, "Tacos are great!")
# "Burritos are fantastic!"
```

*Not-found indexing and decoding contracts:* `Str.char_at()`, `Str.position()`, and `Str.excerpt()` return `None` when out of bounds or absent; `Str.from_base64()` raises `ValueError` on invalid Base64 or non-UTF-8 input.

### 3. Case Conversion, Inflection, Transliteration & Markdown

```python
from swiftpy import Str

Str.camel("foo_bar")                         # "fooBar"
Str.studly("foo_bar")                        # "FooBar"
Str.snake("APIKey")                          # "api_key"
Str.kebab("fooBar")                          # "foo-bar"
Str.headline("EmailNotificationSent")        # "Email Notification Sent"
Str.initials("Akeem Salau", capitalize=True)  # "AS"
Str.apa("Creating A Project")                # "Creating a Project"
Str.ucsplit("FooBar")                        # ["Foo", "Bar"]

Str.plural("child", 2)                       # "children"
Str.plural_studly("VerifiedHuman")           # "VerifiedHumans"
Str.counted("order", 1000)                   # "1,000 orders"
Str.singular("children")                     # "child"

Str.ascii("û")                               # "u"
Str.transliterate("ⓣⓔⓢⓣ@ⓛⓐⓡⓐⓥⓔⓛ.ⓒⓞⓜ")      # "test@laravel.com"
Str.slug("SwiftPY 0.5 Framework", "-")       # "swiftpy-05-framework"
Str.unslug("swiftpy-05-framework")           # "Swiftpy 05 Framework"
Str.unslug("the-art-of-war", style="apa")    # "The Art of War"
Str.unslug("my_first_post", separator="_")   # "My First Post"
```

> **Note on `Str.unslug()` vs. `Str.headline()`:** Slugs discard original casing, punctuation, diacritics, and dictionary substitutions (`@` -> `at`), so `Str.unslug()` is inherently lossy; its contract guarantees round-trip stability (`Str.slug(Str.unslug(s, sep), sep) == s` for generated slugs). Unlike `Str.headline()`, which splits across all separators and camelCase/acronym runs, `Str.unslug()` splits strictly on the chosen `separator` in a single pass and supports `style="title"` (default) or `style="apa"` minor-word casing.

By default, `Str.markdown()` and `Str.inline_markdown()` render GitHub-Flavored Markdown safely with raw HTML stripped (`html_input="strip"`) and an explicit safe-scheme allowlist (`http`, `https`, `mailto`, `tel`, plus relative and fragment links) enforced by `allow_unsafe_links=False` (blocking `javascript:`, `vbscript:`, `file:`, `data:`, `blob:`, and other non-allowlisted URI schemes):

```python
from swiftpy import Str

Str.markdown("# SwiftPY")
# "<h1>SwiftPY</h1>"

Str.inline_markdown("**SwiftPY**")
# "<strong>SwiftPY</strong>"

Str.markdown(
    'Inject: <script>alert("Hello XSS!");</script>',
    {"html_input": "strip", "allow_unsafe_links": False},
)
# "<p>Inject: alert(&quot;Hello XSS!&quot;);</p>"
```

### 4. Random Strings, Passwords, UUIDs & ULIDs

All identifiers and passwords use Python's cryptographically secure `secrets` module:

```python
from swiftpy import Str, now

token = Str.random(40)
secret = Str.password(24)

v4 = Str.uuid()           # uuid.UUID (version 4)
ordered = Str.ordered_uuid()  # monotonic timestamp-first UUID
v7 = Str.uuid7(time=now())    # RFC 9562 UUIDv7
ulid = Str.ulid()         # 26-char Crockford Base32 monotonic ULID
```

For concurrent tests, use the task-isolated context managers `Str.fake_random_strings()`, `Str.fake_uuids()`, and `Str.fake_ulids()` (process-wide `create_*_using()` / `create_*_normally()` hooks are also supported for sequential setups):

```python
from uuid import UUID
from swiftpy import Str

with Str.fake_random_strings(lambda n: "x" * n):
    assert Str.random(5) == "xxxxx"

with Str.fake_uuids(lambda: UUID("eadbfeac-5258-45c2-bab7-ccb9b5ef74f9")):
    assert str(Str.uuid()) == "eadbfeac-5258-45c2-bab7-ccb9b5ef74f9"
```

---

## Fluent Strings (`Stringable`)

`Str.of(value)` (or `string(value)`) constructs an immutable `Stringable` wrapper. Every transformation returns a new `Stringable` instance; terminal methods return native `bool`, `int`, `str | None`, `list[str]`, `HtmlString`, or `Uri`:

```python
from swiftpy import Str, string

slug = (
    Str.of("  Hello World  ")
    .trim()
    .append("!")
    .when_contains("World", lambda s: s.lower())
    .slug("-")
    .to_string()
)
# "hello-world"

title = Str.of("the-art-of-war").unslug(style="apa").to_string()
# "The Art of War"

proxy_snake = string().snake("FooBar")  # "foo_bar"
```

`Stringable` also integrates directly with SwiftPY's path helpers (`basename`, `dirname`), scanning (`scan` / `explode` / `split` — where `split` follows Python `re.split` semantics and emits regex capturing groups unless non-capturing `(?:...)` groups are used), encryption (`encrypt` / `decrypt` via `swiftpy.support.crypt`), hashing (`hash`), HTML rendering (`strip_tags`, `to_html_string`), and URIs (`to_uri`):

```python
from swiftpy import Str

parts = Str.of("filename.jpg").scan(r"%[^.].%s")  # ["filename", "jpg"]
uri = Str.of("https://example.com").to_uri().with_query({"page": 1})
safe_html = Str.of("<strong>Trusted</strong>").to_html_string()
```

---

## Translation Pluralization (`trans_choice`, `__()`)

`Translator.choice()`, `Translator.achoice()`, `trans_choice()`, `atrans_choice()`, and `__()` extend SwiftPY's JSON localization catalogs with pipe and numeric-interval plural forms:

```python
from swiftpy import __, atrans_choice, trans_choice

# Simple singular/plural pipe forms
msg = trans_choice("messages.apples", 5)

# Exact & interval ranges with automatic :count substitution
# e.g. "{0} There are none|[1,19] There are some (:count)|[20,*] There are many (:count)"
label = trans_choice("messages.ranges", 5)
async_label = await atrans_choice("messages.ranges", ["a", "b"])
alias = __("messages.welcome", {"name": "Ada"})
```

---

## Important Defaults & Production Safeguards

1. **Strict `Stringable` Equality:** `Stringable` does not subclass `str` and enforces `Stringable`-to-`Stringable` equality (`==`). Compare with plain strings via `str(s)`, `s.value()`, or `s.exactly("...")`.
2. **Markdown XSS Protection:** Both `Str.markdown()` and `Str.inline_markdown()` default to `html_input="strip"` and `allow_unsafe_links=False` (allowing only relative/fragment links and the `http`, `https`, `mailto`, and `tel` URI schemes). Only enable `html_input="allow"` or `allow_unsafe_links=True` for trusted input, and sanitize untrusted rich HTML with a dedicated HTML sanitizer if user-authored tags must be preserved.
3. **Naive `datetime` Rejection:** `Str.uuid7(time=...)` and `Str.ulid(time=...)` require timezone-aware `datetime` values (such as `now()`) and raise `ValueError` on naive datetimes.
4. **Concurrency-Safe Test Fakes:** Avoid calling `create_random_strings_using()`, `create_uuids_using()`, or `create_ulids_using()` inside concurrent async handlers or parallel tests; prefer `with Str.fake_random_strings(...)`, `with Str.fake_uuids(...)`, and `with Str.fake_ulids(...)`.
5. **Bounded Inputs:** Repetition, padding, wildcard matching, JSON checks, URL checks, Markdown rendering, and `scan()` formats enforce bounded sizes to guard the event loop against OOM and ReDoS attacks.

---

## Next Step

Continue to [Helpers & Support Utilities](2026-11-15-helpers-and-support-utilities.md) or [Package Development](2026-11-15-package-development.md) to pair `Str`, `Stringable`, `HtmlString`, and `trans_choice()` with `Arr`, `Number`, `ViewEngine`, and package localization catalogs.
