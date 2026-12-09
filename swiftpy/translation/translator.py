"""
Asynchronous-safe, zero-dependency localization and package translation subsystem.
"""

from __future__ import annotations

import asyncio
import json
import logging
import math
import os
import re
import stat
import threading
from collections import OrderedDict
from collections.abc import Generator, Mapping, Sized
from contextlib import contextmanager
from contextvars import ContextVar
from functools import lru_cache
from os import PathLike
from pathlib import Path
from typing import Any, ClassVar, Final, Self

from swiftpy.core.config import Config
from swiftpy.core.container import get_container
from swiftpy.filesystem.exceptions import PathTraversalError
from swiftpy.filesystem.paths import PathNormalizer

logger = logging.getLogger("swiftpy.translation")

_FALSY_DEBUG_STRINGS: Final[frozenset[str]] = frozenset({"", "0", "false", "no", "off"})

_LOCALE_RE: Final[re.Pattern[str]] = re.compile(
    r"^[A-Za-z]{2,8}(?:[_-][A-Za-z0-9]{1,8})*$"
)
_NAMESPACE_RE: Final[re.Pattern[str]] = re.compile(r"^[A-Za-z][A-Za-z0-9_-]{0,63}$")
_GROUP_RE: Final[re.Pattern[str]] = re.compile(
    r"^[A-Za-z0-9_-]+(?:/[A-Za-z0-9_-]+)*$"
)
_MAX_CATALOG_BYTES: Final[int] = 2 * 1024 * 1024
_MAX_CATALOG_CACHE: Final[int] = 4096

_locale_overrides_var: ContextVar[dict[int, str] | None] = ContextVar(
    "_swiftpy_translator_locale_overrides",
    default=None,
)


class TranslationError(ValueError):
    """Raised when a locale, translation namespace, group, or catalog file is invalid."""


def _has_control_or_backslash(value: str) -> bool:
    return "\\" in value or any(ord(ch) < 0x20 or ord(ch) == 0x7F for ch in value)


def _validate_locale(locale: object) -> str:
    if not isinstance(locale, str):
        raise TypeError(f"Locale must be a str, got {type(locale).__name__}.")
    cleaned = locale.strip()
    if not cleaned or _has_control_or_backslash(cleaned) or not _LOCALE_RE.fullmatch(cleaned):
        raise TranslationError(
            f"Invalid locale {locale!r}: expected BCP-47/POSIX tag such as 'en', 'fr', or 'en_US'."
        )
    return cleaned


def _validate_namespace(namespace: object) -> str:
    if not isinstance(namespace, str):
        raise TypeError(f"Translation namespace must be a str, got {type(namespace).__name__}.")
    cleaned = namespace.strip()
    if not cleaned or _has_control_or_backslash(cleaned) or not _NAMESPACE_RE.fullmatch(cleaned):
        raise TranslationError(
            f"Invalid translation namespace {namespace!r}: must match ^[A-Za-z][A-Za-z0-9_-]{{0,63}}$."
        )
    return cleaned


def _validate_group(group: str) -> str:
    if not group or _has_control_or_backslash(group) or not _GROUP_RE.fullmatch(group):
        raise TranslationError(
            f"Invalid translation group {group!r}: malformed or traversing group path."
        )
    try:
        clean = PathNormalizer.normalize(group)
    except PathTraversalError as exc:
        raise TranslationError(str(exc)) from exc
    if not clean or not _GROUP_RE.fullmatch(clean):
        raise TranslationError(f"Invalid translation group {group!r}.")
    return clean


def _coerce_dir_path(path: str | PathLike[str], *, anchor: Path, label: str) -> Path:
    if isinstance(path, (bytes, bytearray, memoryview)):
        raise TypeError(f"{label} must be str or PathLike[str], not bytes.")
    raw = os.fspath(path)
    if not isinstance(raw, str) or not raw.strip():
        raise TranslationError(f"{label} must be a non-empty path.")
    candidate = Path(raw)
    return candidate if candidate.is_absolute() else anchor / candidate


def _lookup_nested_message(catalog: Mapping[str, Any], item_path: str) -> str | None:
    if item_path in catalog:
        direct = catalog[item_path]
        return direct if isinstance(direct, str) else None
    if "." not in item_path:
        return None
    curr: Any = catalog
    for segment in item_path.split("."):
        if not segment or not isinstance(curr, Mapping) or segment not in curr:
            return None
        curr = curr[segment]
    return curr if isinstance(curr, str) else None


def _is_debug_disabled(debug_flag: Any) -> bool:
    if debug_flag is None:
        return False
    if isinstance(debug_flag, bool):
        return not debug_flag
    if isinstance(debug_flag, str):
        return debug_flag.strip().lower() in _FALSY_DEBUG_STRINGS
    return not bool(debug_flag)


@lru_cache(maxsize=256)
def _compile_replace_pattern(ordered_tokens: tuple[str, ...]) -> re.Pattern[str]:
    return re.compile("|".join(re.escape(tok) for tok in ordered_tokens))


_EXACT_COUNT_RE: Final[re.Pattern[str]] = re.compile(
    r"^\s*\{(-?\d+(?:\.\d+)?)\}\s*(.*)$",
    re.DOTALL,
)
_INTERVAL_COUNT_RE: Final[re.Pattern[str]] = re.compile(
    r"^\s*([\[\]])\s*(\*|-?\d+(?:\.\d+)?)\s*,\s*(\*|-?\d+(?:\.\d+)?)\s*([\[\]])\s*(.*)$",
    re.DOTALL,
)


def _coerce_choice_count(number: float | Sized) -> float:
    if isinstance(number, bool):
        raise TypeError("trans_choice() number cannot be a bool.")
    if isinstance(number, (int, float)):
        if not math.isfinite(number):
            raise ValueError(f"trans_choice() number must be finite, got {number!r}.")
        return number
    if isinstance(number, (str, bytes, bytearray, memoryview)):
        raise TypeError(
            f"trans_choice() number must be numeric or a non-string Sized collection, got {type(number).__name__}."
        )
    if isinstance(number, Sized):
        return len(number)
    raise TypeError(
        f"trans_choice() number must be numeric or Sized, got {type(number).__name__}."
    )


def _split_plural_segments(line: str) -> list[str]:
    segments: list[str] = []
    cur: list[str] = []
    idx = 0
    n = len(line)
    while idx < n:
        ch = line[idx]
        if ch == "\\" and idx + 1 < n and line[idx + 1] == "|":
            cur.append("|")
            idx += 2
            continue
        if ch == "|":
            segments.append("".join(cur))
            cur = []
        else:
            cur.append(ch)
        idx += 1
    segments.append("".join(cur))
    return segments


def _select_plural_form(line: str, count: float) -> str:
    segments = _split_plural_segments(line)
    fallback_forms: list[str] = []

    for segment in segments:
        exact_match = _EXACT_COUNT_RE.match(segment)
        if exact_match is not None:
            target = float(exact_match.group(1))
            if float(count) == target:
                return exact_match.group(2)
            continue

        interval_match = _INTERVAL_COUNT_RE.match(segment)
        if interval_match is not None:
            left_br, raw_low, raw_high, right_br, body = interval_match.groups()
            left_ok = (
                True
                if raw_low == "*"
                else (
                    float(count) >= float(raw_low)
                    if left_br == "["
                    else float(count) > float(raw_low)
                )
            )
            right_ok = (
                True
                if raw_high == "*"
                else (
                    float(count) <= float(raw_high)
                    if right_br == "]"
                    else float(count) < float(raw_high)
                )
            )
            if left_ok and right_ok:
                return body
            continue

        fallback_forms.append(segment)

    if not fallback_forms:
        last_seg = segments[-1]
        exact_match = _EXACT_COUNT_RE.match(last_seg)
        if exact_match is not None:
            return exact_match.group(2)
        interval_match = _INTERVAL_COUNT_RE.match(last_seg)
        if interval_match is not None:
            return interval_match.group(5)
        return last_seg

    if len(fallback_forms) == 1:
        return fallback_forms[0]
    index = 0 if count == 1 else 1
    return fallback_forms[min(index, len(fallback_forms) - 1)]


def _apply_replacements(text: str, replace: Mapping[str, Any] | None) -> str:
    if not replace:
        return text
    token_map: dict[str, str] = {}
    for raw_key, raw_val in replace.items():
        if not isinstance(raw_key, str) or not raw_key:
            continue
        val_str = str(raw_val)
        token_map[f":{raw_key}"] = val_str
        token_map[f":{raw_key.upper()}"] = val_str.upper()
        cap_key = raw_key[:1].upper() + raw_key[1:]
        cap_val = (val_str[:1].upper() + val_str[1:]) if val_str else ""
        token_map.setdefault(f":{cap_key}", cap_val)
    if not token_map:
        return text
    ordered = tuple(sorted(token_map.keys(), key=len, reverse=True))
    pattern = _compile_replace_pattern(ordered)
    return pattern.sub(lambda m: token_map[m.group(0)], text)


class Translator:
    """
    Container-scoped localization catalog loader supporting application translations,
    namespaced package catalogs with ``lang/vendor/<namespace>`` overrides, flat JSON
    string translations, fallback locales, and task-isolated ``ContextVar`` locale scoping.
    """

    _fallback_instance: ClassVar[Translator | None] = None

    def __init__(
        self,
        lang_dir: str | PathLike[str] | None = None,
        *,
        config: Config | None = None,
        base_path: Path | None = None,
        locale: str | None = None,
        fallback_locale: str | None = None,
        auto_reload: bool | None = None,
    ) -> None:
        anchor = base_path if base_path is not None else Path.cwd()
        self._anchor = anchor

        if lang_dir is not None:
            self._lang_dir = _coerce_dir_path(lang_dir, anchor=anchor, label="lang_dir")
        else:
            cfg_lang_path = config.get("app.lang_path") if config is not None else None
            if isinstance(cfg_lang_path, (str, PathLike)) and str(cfg_lang_path).strip():
                self._lang_dir = _coerce_dir_path(
                    cfg_lang_path, anchor=anchor, label="app.lang_path"
                )
            else:
                self._lang_dir = anchor / "lang"
        self._resolved_lang_dir: Path = self._lang_dir.resolve()

        if auto_reload is not None:
            if not isinstance(auto_reload, bool):
                raise TypeError(
                    f"Translator auto_reload must be bool or None, got {type(auto_reload).__name__}."
                )
            self._auto_reload = auto_reload
        else:
            debug_flag = config.get("app.debug") if config is not None else None
            self._auto_reload = not _is_debug_disabled(debug_flag)

        raw_locale = (
            locale
            if locale is not None
            else (config.get("app.locale") if config is not None else None)
        )
        self._default_locale: str = (
            _validate_locale(raw_locale)
            if isinstance(raw_locale, str) and raw_locale.strip()
            else "en"
        )

        raw_fallback = (
            fallback_locale
            if fallback_locale is not None
            else (config.get("app.fallback_locale") if config is not None else None)
        )
        self._fallback_locale: str = (
            _validate_locale(raw_fallback)
            if isinstance(raw_fallback, str) and raw_fallback.strip()
            else "en"
        )

        self._namespaces: dict[str, list[Path]] = {}
        self._resolved_namespaces: dict[str, list[Path]] = {}
        self._resolved_vendor_roots: dict[str, Path] = {}
        self._json_paths: list[Path] = []
        self._resolved_json_paths: list[Path] = []
        self._lock = threading.RLock()
        self._catalog_cache: OrderedDict[
            tuple[Path, str], tuple[int, int, dict[str, Any] | None]
        ] = OrderedDict()

    @classmethod
    def get_instance(cls) -> Translator:
        """Resolve the active application's ``Translator`` or a standalone fallback."""
        try:
            container = get_container()
            if container.has(cls):
                return container.resolve(cls)
        except RuntimeError:
            pass
        if cls._fallback_instance is None:
            cls._fallback_instance = cls()
        return cls._fallback_instance

    @classmethod
    def set_instance(cls, translator: Translator | None) -> None:
        """Override or clear the standalone fallback ``Translator`` instance."""
        cls._fallback_instance = translator

    @property
    def lang_dir(self) -> Path:
        """Application root localization directory (default ``<project_root>/lang``)."""
        return self._lang_dir

    @property
    def fallback_locale(self) -> str:
        """Configured fallback locale identifier."""
        return self._fallback_locale

    def locale(self) -> str:
        """Return the active locale for the current async task / context."""
        overrides = _locale_overrides_var.get()
        if overrides is not None:
            scoped = overrides.get(id(self))
            if scoped is not None:
                return scoped
        return self._default_locale

    def set_locale(self, locale: str) -> None:
        """Set the instance's default locale (intended for app boot/configuration)."""
        self._default_locale = _validate_locale(locale)

    def set_fallback_locale(self, locale: str) -> None:
        """Set the instance's fallback locale."""
        self._fallback_locale = _validate_locale(locale)

    @contextmanager
    def with_locale(self, locale: str) -> Generator[None, None, None]:
        """Temporarily override the locale for the current asyncio task/context."""
        clean = _validate_locale(locale)
        current = _locale_overrides_var.get()
        updated = dict(current) if current is not None else {}
        updated[id(self)] = clean
        token = _locale_overrides_var.set(updated)
        try:
            yield
        finally:
            _locale_overrides_var.reset(token)

    def add_namespace(self, namespace: str, path: str | PathLike[str]) -> Self:
        """Register a package translation directory under ``namespace``."""
        clean_ns = _validate_namespace(namespace)
        target = _coerce_dir_path(path, anchor=self._anchor, label="Translation path")
        resolved = target.resolve()
        with self._lock:
            dirs = self._namespaces.setdefault(clean_ns, [])
            if target not in dirs:
                dirs.append(target)
                self._resolved_namespaces.setdefault(clean_ns, []).append(resolved)
                self._catalog_cache.clear()
        return self

    def add_json_path(self, path: str | PathLike[str]) -> Self:
        """Register a directory containing flat ``<locale>.json`` translation catalogs."""
        target = _coerce_dir_path(path, anchor=self._anchor, label="JSON translation path")
        resolved = target.resolve()
        with self._lock:
            if target not in self._json_paths:
                self._json_paths.append(target)
                self._resolved_json_paths.append(resolved)
                self._catalog_cache.clear()
        return self

    @property
    def namespaces(self) -> dict[str, tuple[Path, ...]]:
        """Return registered translation namespaces mapped to their directories."""
        with self._lock:
            return {ns: tuple(paths) for ns, paths in self._namespaces.items()}

    @property
    def json_paths(self) -> tuple[Path, ...]:
        """Return registered directories for flat JSON translations."""
        with self._lock:
            return tuple(self._json_paths)

    def clear_cache(self) -> None:
        """Clear in-memory cached JSON translation catalogs."""
        with self._lock:
            self._catalog_cache.clear()

    def _cache_put(
        self,
        cache_key: tuple[Path, str],
        value: tuple[int, int, dict[str, Any] | None],
    ) -> None:
        with self._lock:
            if cache_key in self._catalog_cache:
                self._catalog_cache.move_to_end(cache_key)
            elif len(self._catalog_cache) >= _MAX_CATALOG_CACHE:
                self._catalog_cache.popitem(last=False)
            self._catalog_cache[cache_key] = value

    def _read_catalog(self, resolved_root: Path, rel_path: str) -> dict[str, Any] | None:
        cache_key = (resolved_root, rel_path)
        if not self._auto_reload:
            with self._lock:
                cached = self._catalog_cache.get(cache_key)
                if cached is not None:
                    self._catalog_cache.move_to_end(cache_key)
                    return cached[2]

        candidate = (resolved_root / rel_path).resolve()
        if not candidate.is_relative_to(resolved_root):
            raise TranslationError(
                f"Translation file '{rel_path}' escapes configured directory '{resolved_root}'."
            )
        try:
            st = candidate.stat()
        except OSError:
            if not self._auto_reload:
                self._cache_put(cache_key, (0, 0, None))
            return None
        if not stat.S_ISREG(st.st_mode):
            if not self._auto_reload:
                self._cache_put(cache_key, (0, 0, None))
            return None
        if st.st_size > _MAX_CATALOG_BYTES:
            raise TranslationError(
                f"Translation catalog '{candidate}' exceeds maximum size of {_MAX_CATALOG_BYTES} bytes."
            )

        with self._lock:
            cached = self._catalog_cache.get(cache_key)
            if (
                cached is not None
                and cached[2] is not None
                and cached[0] == st.st_mtime_ns
                and cached[1] == st.st_size
            ):
                self._catalog_cache.move_to_end(cache_key)
                return cached[2]

        try:
            raw_text = candidate.read_text(encoding="utf-8")
            parsed = json.loads(raw_text)
        except (OSError, UnicodeDecodeError, json.JSONDecodeError) as exc:
            raise TranslationError(
                f"Failed to load translation catalog '{candidate}': {exc}"
            ) from exc

        if not isinstance(parsed, dict):
            raise TranslationError(
                f"Translation catalog '{candidate}' must contain a JSON object at top level."
            )

        self._cache_put(cache_key, (st.st_mtime_ns, st.st_size, parsed))
        return parsed

    def _candidate_locales(self, locale: str | None, *, fallback: bool) -> list[str]:
        active = _validate_locale(locale) if locale is not None else self.locale()
        candidates: list[str] = [active]
        if fallback:
            for sep in ("_", "-"):
                if sep in active:
                    base = active.split(sep, 1)[0]
                    if base and base not in candidates:
                        candidates.append(base)
            if self._fallback_locale not in candidates:
                candidates.append(self._fallback_locale)
        return candidates

    def _vendor_override_root(self, namespace: str) -> Path:
        with self._lock:
            root = self._resolved_vendor_roots.get(namespace)
            if root is None:
                root = (self._resolved_lang_dir / "vendor" / namespace).resolve()
                self._resolved_vendor_roots[namespace] = root
            return root

    def _lookup_namespaced(
        self,
        namespace: str,
        rest: str,
        loc: str,
    ) -> str | None:
        override_root = self._vendor_override_root(namespace)
        pkg_roots = self._resolved_namespaces.get(namespace, [])

        if "." in rest:
            raw_group, item_path = rest.split(".", 1)
            group = _validate_group(raw_group)
            rel_file = f"{loc}/{group}.json"
            override_cat = self._read_catalog(override_root, rel_file)
            if override_cat is not None:
                found = _lookup_nested_message(override_cat, item_path)
                if found is not None:
                    return found
            for root in reversed(pkg_roots):
                pkg_cat = self._read_catalog(root, rel_file)
                if pkg_cat is not None:
                    found = _lookup_nested_message(pkg_cat, item_path)
                    if found is not None:
                        return found
            return None

        rel_flat = f"{loc}.json"
        override_flat = self._read_catalog(override_root, rel_flat)
        if override_flat is not None:
            val = override_flat.get(rest)
            if isinstance(val, str):
                return val
        for root in reversed(pkg_roots):
            pkg_flat = self._read_catalog(root, rel_flat)
            if pkg_flat is not None:
                val = pkg_flat.get(rest)
                if isinstance(val, str):
                    return val
        return None

    def _lookup_global(self, key: str, loc: str) -> str | None:
        rel_flat = f"{loc}.json"
        app_flat = self._read_catalog(self._resolved_lang_dir, rel_flat)
        if app_flat is not None:
            val = app_flat.get(key)
            if isinstance(val, str):
                return val
        for root in reversed(self._resolved_json_paths):
            pkg_flat = self._read_catalog(root, rel_flat)
            if pkg_flat is not None:
                val = pkg_flat.get(key)
                if isinstance(val, str):
                    return val

        if "." in key:
            raw_group, item_path = key.split(".", 1)
            if ".." in raw_group or (raw_group.startswith("/") or raw_group.endswith("/")):
                _validate_group(raw_group)
            elif _GROUP_RE.fullmatch(raw_group):
                group = _validate_group(raw_group)
                rel_group = f"{loc}/{group}.json"
                group_cat = self._read_catalog(self._resolved_lang_dir, rel_group)
                if group_cat is not None:
                    return _lookup_nested_message(group_cat, item_path)
        return None

    def _resolve_raw(
        self,
        key: str,
        *,
        locale: str | None = None,
        fallback: bool = True,
    ) -> str | None:
        if not isinstance(key, str):
            raise TypeError(f"Translation key must be a str, got {type(key).__name__}.")
        if (
            not key
            or _has_control_or_backslash(key)
            or "\x00" in key
            or any(seg == ".." for seg in key.split("/"))
        ):
            raise TranslationError(f"Invalid translation key {key!r}.")

        locales = self._candidate_locales(locale, fallback=fallback)

        if "::" in key:
            if key.count("::") > 1:
                raise TranslationError(
                    f"Invalid translation key {key!r}: multiple '::' separators."
                )
            raw_ns, rest = key.split("::", 1)
            namespace = _validate_namespace(raw_ns)
            if not rest:
                raise TranslationError(f"Invalid translation key {key!r}: empty key.")
            for loc in locales:
                found = self._lookup_namespaced(namespace, rest, loc)
                if found is not None:
                    return found
            return None

        for loc in locales:
            found = self._lookup_global(key, loc)
            if found is not None:
                return found
        return None

    def has(
        self,
        key: str,
        locale: str | None = None,
        *,
        fallback: bool = True,
    ) -> bool:
        """Return True if a translation exists for ``key``."""
        return self._resolve_raw(key, locale=locale, fallback=fallback) is not None

    def get(
        self,
        key: str,
        replace: Mapping[str, Any] | None = None,
        locale: str | None = None,
        *,
        fallback: bool = True,
    ) -> str:
        """
        Translate ``key`` with optional ``:placeholder`` substitution and locale override.
        Returns ``key`` unchanged when no translation exists.
        """
        resolved = self._resolve_raw(key, locale=locale, fallback=fallback)
        text = resolved if resolved is not None else key
        return _apply_replacements(text, replace)

    async def aget(
        self,
        key: str,
        replace: Mapping[str, Any] | None = None,
        locale: str | None = None,
        *,
        fallback: bool = True,
    ) -> str:
        """
        Translate ``key`` asynchronously without blocking the event loop on cold disk reads.
        """
        effective_locale = _validate_locale(locale) if locale is not None else self.locale()
        return await asyncio.to_thread(
            self.get,
            key,
            replace,
            effective_locale,
            fallback=fallback,
        )

    def choice(
        self,
        key: str,
        number: float | Sized,
        replace: Mapping[str, Any] | None = None,
        locale: str | None = None,
        *,
        fallback: bool = True,
    ) -> str:
        """
        Translate ``key`` using count-based pluralization and ``:count`` substitution.
        """
        count = _coerce_choice_count(number)
        resolved = self._resolve_raw(key, locale=locale, fallback=fallback)
        if resolved is None and "|" not in key:
            return _apply_replacements(key, replace)

        line = resolved if resolved is not None else key
        chosen = _select_plural_form(line, count)
        rep_map: dict[str, Any] = dict(replace) if replace is not None else {}
        if "count" not in rep_map:
            rep_map["count"] = int(count) if isinstance(count, int) or count.is_integer() else count
        return _apply_replacements(chosen, rep_map)

    async def achoice(
        self,
        key: str,
        number: float | Sized,
        replace: Mapping[str, Any] | None = None,
        locale: str | None = None,
        *,
        fallback: bool = True,
    ) -> str:
        """
        Translate ``key`` asynchronously with count-based pluralization without blocking on cold disk reads.
        """
        _coerce_choice_count(number)
        effective_locale = _validate_locale(locale) if locale is not None else self.locale()
        return await asyncio.to_thread(
            self.choice,
            key,
            number,
            replace,
            effective_locale,
            fallback=fallback,
        )

    async def apreload(self) -> None:
        """Preload registered JSON catalogs off the asyncio event loop."""
        with self._lock:
            roots: list[Path] = [
                self._resolved_lang_dir,
                *self._resolved_json_paths,
                *(p for dirs in self._resolved_namespaces.values() for p in dirs),
            ]
            vendor_roots = [self._vendor_override_root(ns) for ns in self._namespaces]
        roots.extend(vendor_roots)

        def _warm_sync() -> None:
            for root in roots:
                if not root.is_dir():
                    continue
                for json_file in root.rglob("*.json"):
                    rel = str(json_file.relative_to(root)).replace("\\", "/")
                    try:
                        self._read_catalog(root, rel)
                    except TranslationError as exc:
                        logger.warning("Skipping invalid translation catalog during preload: %s", exc)

        await asyncio.to_thread(_warm_sync)


def trans(
    key: str,
    replace: Mapping[str, Any] | None = None,
    locale: str | None = None,
) -> str:
    """Translate ``key`` using the active ``Translator`` instance."""
    return Translator.get_instance().get(key, replace=replace, locale=locale)


async def atrans(
    key: str,
    replace: Mapping[str, Any] | None = None,
    locale: str | None = None,
) -> str:
    """Translate ``key`` asynchronously using the active ``Translator`` instance."""
    return await Translator.get_instance().aget(key, replace=replace, locale=locale)


def __(
    key: str,
    replace: Mapping[str, Any] | None = None,
    locale: str | None = None,
) -> str:
    """Translate ``key`` using the active ``Translator`` instance (alias for ``trans()``)."""
    return trans(key, replace=replace, locale=locale)


def trans_choice(
    key: str,
    number: float | Sized,
    replace: Mapping[str, Any] | None = None,
    locale: str | None = None,
) -> str:
    """Translate ``key`` with count-based pluralization using the active ``Translator``."""
    return Translator.get_instance().choice(key, number, replace=replace, locale=locale)


async def atrans_choice(
    key: str,
    number: float | Sized,
    replace: Mapping[str, Any] | None = None,
    locale: str | None = None,
) -> str:
    """Translate ``key`` asynchronously with count-based pluralization."""
    return await Translator.get_instance().achoice(
        key, number, replace=replace, locale=locale
    )


__all__ = [
    "TranslationError",
    "Translator",
    "__",
    "atrans",
    "atrans_choice",
    "trans",
    "trans_choice",
]
