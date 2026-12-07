from __future__ import annotations

import copy
import hashlib
import json
import logging
import math
import os
import tempfile
from collections.abc import Mapping
from contextvars import ContextVar
from importlib.util import module_from_spec, spec_from_file_location
from os import PathLike
from pathlib import Path
from typing import Any

from swiftpy.core.container import get_container

logger = logging.getLogger("swiftpy.core.config")

_MISSING = object()
_active_env_var: ContextVar[Mapping[str, str] | None] = ContextVar(
    "_swiftpy_active_env", default=None
)


class ConfigurationError(ValueError):
    """Raised when configuration values are malformed or invalid."""


def _deep_merge_defaults(
    defaults: Mapping[str, Any],
    overrides: Mapping[str, Any],
) -> dict[str, Any]:
    merged: dict[str, Any] = {}
    for k, default_val in defaults.items():
        if k in overrides:
            override_val = overrides[k]
            if isinstance(override_val, Mapping) and isinstance(default_val, Mapping):
                merged[k] = _deep_merge_defaults(default_val, override_val)
            else:
                merged[k] = copy.deepcopy(override_val)
        else:
            merged[k] = copy.deepcopy(default_val)
    for k, override_val in overrides.items():
        if k not in merged:
            merged[k] = copy.deepcopy(override_val)
    return merged


def _validate_cache_serializable(value: Any, path: str = "") -> None:
    if callable(value):
        raise ConfigurationError(
            f"Configuration key '{path or '<root>'}' contains a callable/closure, "
            "which cannot be serialized into config cache."
        )
    if isinstance(value, dict):
        for k, v in value.items():
            next_path = f"{path}.{k}" if path else str(k)
            _validate_cache_serializable(v, next_path)
    elif isinstance(value, (list, tuple)):
        for idx, item in enumerate(value):
            _validate_cache_serializable(item, f"{path}[{idx}]")


def _parse_dotenv(dotenv_path: Path) -> dict[str, str]:
    """Parse a `.env` file into key-value pairs without mutating `os.environ`."""
    if not dotenv_path.is_file():
        return {}

    parsed: dict[str, str] = {}
    try:
        content = dotenv_path.read_text(encoding="utf-8")
    except OSError as exc:
        logger.warning("Failed to read .env file %s: %s", dotenv_path, exc)
        return {}

    for raw_line in content.splitlines():
        line = raw_line.strip()
        if not line or line.startswith("#"):
            continue
        if line.startswith("export "):
            line = line[len("export ") :].strip()
        if "=" not in line:
            continue
        key, val = line.split("=", 1)
        key = key.strip()
        if not key:
            continue
        val = val.strip()
        if len(val) >= 2 and val[0] == val[-1] and val[0] in ('"', "'"):
            quote = val[0]
            inner = val[1:-1]
            if quote == '"':
                inner = (
                    inner.replace('\\"', '"')
                    .replace("\\n", "\n")
                    .replace("\\r", "\r")
                    .replace("\\t", "\t")
                )
            val = inner
        elif " #" in val:
            val = val.split(" #", 1)[0].rstrip()
        parsed[key] = val
    return parsed


def env(key: str, default: Any = None) -> Any:
    """Retrieve environment variables from active config load context or `os.environ`."""
    active_env = _active_env_var.get()
    if active_env is not None:
        return active_env.get(key, default)
    return os.getenv(key, default)


def env_bool(key: str, default: bool = False) -> bool:
    """Retrieve an environment variable parsed strictly as a boolean."""
    active_env = _active_env_var.get()
    raw = active_env.get(key) if active_env is not None else os.getenv(key)
    if raw is None:
        return default
    return raw.strip().lower() in ("true", "1", "yes", "on")


class Config:
    """
    Application configuration repository.
    Supports dot-notation access for nested dictionaries and environment variable merging.
    """

    _instance: Config | None = None

    def __init__(self, data: dict[str, Any] | None = None) -> None:
        self._data: dict[str, Any] = copy.deepcopy(data) if data else {}
        self._is_cached: bool = False
        self._env_vars: dict[str, str] | None = None

    @property
    def is_cached(self) -> bool:
        """Return True when configuration was loaded from serialized cache."""
        return self._is_cached

    @classmethod
    def get_instance(cls) -> Config:
        """
        Retrieve the active application's Config from the current container,
        falling back to a default loaded Config when no application is active.
        """
        try:
            container = get_container()
            if container.has(cls):
                return container.resolve(cls)
        except RuntimeError:
            pass

        if cls._instance is None:
            cls._instance = cls.load()
        return cls._instance

    @classmethod
    def load(
        cls,
        config_dir: str | Path = "config",
        env: dict[str, str] | None = None,
        *,
        strict: bool = True,
        ignore_cache: bool = False,
    ) -> Config:
        """
        Load configuration files from config_dir and merge with environment variables.
        When `strict=True` (the default), broken or invalid config files raise `ConfigurationError`.
        When `strict=False`, broken config files log a warning and are skipped.
        """
        config_path = Path(config_dir)
        project_root = config_path.resolve().parent
        cache_path = project_root / "bootstrap" / "cache" / "config.json"

        if not ignore_cache and env is None and cache_path.is_file():
            try:
                with open(cache_path, "r", encoding="utf-8") as f:
                    cached_data = json.load(f)
                if isinstance(cached_data, dict):
                    instance = cls(cached_data)
                    instance._is_cached = True
                    cls._instance = instance
                    return instance
            except Exception as exc:  # noqa: BLE001
                logger.warning("Failed to load cached config %s: %s", cache_path, exc)

        if env is None:
            dotenv_vars = _parse_dotenv(project_root / ".env")
            env_vars: Mapping[str, str] = {**dotenv_vars, **os.environ}
        else:
            env_vars = env

        data: dict[str, Any] = {}
        token = _active_env_var.set(env_vars)
        try:
            if config_path.is_dir():
                for file in sorted(config_path.glob("*.py")):
                    if file.name.startswith(("_", ".")):
                        continue

                    spec = spec_from_file_location(file.stem, file)
                    if spec and spec.loader:
                        module = module_from_spec(spec)
                        try:
                            spec.loader.exec_module(module)
                        except Exception as exc:
                            if strict:
                                raise ConfigurationError(
                                    f"Failed to load configuration file '{file}': {exc}"
                                ) from exc
                            logger.warning(
                                "Failed to load config file: %s",
                                file,
                                exc_info=True,
                            )
                            continue

                        if hasattr(module, "CONFIG"):
                            if isinstance(module.CONFIG, dict):
                                data[file.stem] = copy.deepcopy(module.CONFIG)
                            elif strict:
                                raise ConfigurationError(
                                    f"Configuration file '{file}' must define CONFIG as a dict, "
                                    f"got {type(module.CONFIG).__name__}."
                                )
        finally:
            _active_env_var.reset(token)

        # Merge environment variables
        cls._merge_env_variables(data, env_vars)

        instance = cls(data)
        instance._env_vars = dict(env_vars)
        cls._instance = instance
        return instance

    def merge_from_file(
        self,
        path: str | PathLike[str],
        key: str,
        *,
        deep: bool = False,
    ) -> None:
        """
        Merge package default configuration from a Python ``CONFIG`` file under ``key``.
        Existing application keys take precedence. No-ops automatically when config is cached.
        """
        if not isinstance(key, str):
            raise TypeError(f"Config key must be a str, got {type(key).__name__}.")
        if not key or key != key.strip() or any(not part for part in key.split(".")):
            raise ConfigurationError(f"Invalid configuration key {key!r}.")

        if self._is_cached:
            return

        if isinstance(path, (bytes, bytearray, memoryview)):
            raise TypeError("Config path must be str or PathLike[str], not bytes.")
        target = Path(os.fspath(path))
        if not target.is_file() or target.suffix != ".py":
            raise ConfigurationError(
                f"Package configuration file '{target}' does not exist or is not a '.py' file."
            )

        env_vars: Mapping[str, str] = (
            self._env_vars if self._env_vars is not None else os.environ
        )
        path_digest = hashlib.sha256(str(target.resolve()).encode("utf-8")).hexdigest()[:16]
        mod_name = f"_swiftpy_pkg_config.{target.stem}_{path_digest}"
        spec = spec_from_file_location(mod_name, target)
        if spec is None or spec.loader is None:
            raise ConfigurationError(f"Cannot load configuration file '{target}'.")

        token = _active_env_var.set(env_vars)
        try:
            module = module_from_spec(spec)
            try:
                spec.loader.exec_module(module)
            except Exception as exc:
                raise ConfigurationError(
                    f"Failed to load configuration file '{target}': {exc}"
                ) from exc
        finally:
            _active_env_var.reset(token)

        if not hasattr(module, "CONFIG") or not isinstance(module.CONFIG, dict):
            raise ConfigurationError(
                f"Configuration file '{target}' must define CONFIG as a dict."
            )

        pkg_cfg: dict[str, Any] = copy.deepcopy(module.CONFIG)
        if self._env_vars is not None:
            top_prefix = key.split(".", 1)[0].upper()
            scoped_env = {
                k: v
                for k, v in self._env_vars.items()
                if k.upper().startswith((f"{top_prefix}_", f"SWIFTPY_{top_prefix}_"))
            }
            if scoped_env:
                staged: dict[str, Any] = {}
                self._set_in_dict(staged, key, pkg_cfg)
                self._merge_env_variables(staged, scoped_env)
                pkg_cfg = self._get_from_dict(staged, key, pkg_cfg)

        existing = self._get_from_dict(self._data, key, _MISSING)
        if existing is _MISSING:
            self._set_in_dict(self._data, key, pkg_cfg)
            return
        if not isinstance(existing, dict):
            return
        if deep:
            self._set_in_dict(self._data, key, _deep_merge_defaults(pkg_cfg, existing))
        else:
            self._set_in_dict(self._data, key, {**pkg_cfg, **existing})

    @classmethod
    def _merge_env_variables(
        cls,
        data: dict[str, Any],
        env_vars: Mapping[str, str],
    ) -> None:
        """
        Merge environment variables into the configuration dictionary.
        Supports deterministic precedence:
        1. Low tier: Standard top-level prefix and single-underscore normalized paths
        2. Medium tier: Double-underscore nested syntax (e.g. DATABASE__POOL__MAX_SIZE)
        3. High tier: Framework-specific SWIFTPY_ prefix (e.g. SWIFTPY_DATABASE__POOL__MAX_SIZE)
        """
        # First, build a map of existing normalized keys to their dotted paths
        existing_paths: dict[str, str] = {}

        def _index_paths(current: dict[str, Any], prefix: str = "") -> None:
            for k, v in current.items():
                if not k:
                    continue
                path = f"{prefix}.{k}" if prefix else k
                norm_key = path.upper().replace(".", "_")
                existing_paths[norm_key] = path
                if isinstance(v, dict):
                    _index_paths(v, path)

        _index_paths(data)

        # Precedence tiers: 1 (single-underscore/prefix) < 2 (double-underscore) < 3 (SWIFTPY_ prefix)
        def _get_tier(raw_k: str) -> int:
            if raw_k.startswith("SWIFTPY_"):
                return 3
            if "__" in raw_k:
                return 2
            return 1

        sorted_env_items = sorted(env_vars.items(), key=lambda item: _get_tier(item[0]))

        for raw_key, raw_val in sorted_env_items:
            if not raw_key:
                continue
            key = raw_key.removeprefix("SWIFTPY_")
            if not key or key.startswith("_") or key.endswith("_"):
                continue

            # 1. Double-underscore nested syntax
            if "__" in key:
                parts = [p.lower() for p in key.split("__")]
                if any(not p or p.startswith("_") or p.endswith("_") for p in parts):
                    continue
                dotted_key = ".".join(parts)
                existing_val = cls._get_from_dict(data, dotted_key, _MISSING)
                coerced = cls._coerce_value(raw_val, existing_val, key=dotted_key)
                cls._set_in_dict(data, dotted_key, coerced)
                continue

            # 2. Match against existing normalized paths
            norm_key = key.upper()
            if norm_key in existing_paths:
                dotted_key = existing_paths[norm_key]
                existing_val = cls._get_from_dict(data, dotted_key, _MISSING)
                coerced = cls._coerce_value(raw_val, existing_val, key=dotted_key)
                cls._set_in_dict(data, dotted_key, coerced)
                continue

            # 3. Standard top-level prefix mapping (e.g. APP_DEBUG -> app.debug, APP_NAME -> app.name)
            if "_" in key:
                parts = key.split("_", 1)
                top = parts[0].lower()
                rest = parts[1].lower()
                if not top or not rest:
                    continue
                if top in data and isinstance(data[top], dict):
                    dotted_key = f"{top}.{rest}"
                    existing_val = cls._get_from_dict(data, dotted_key, _MISSING)
                    coerced = cls._coerce_value(raw_val, existing_val, key=dotted_key)
                    cls._set_in_dict(data, dotted_key, coerced)

    @classmethod
    def _coerce_value(
        cls,
        val: str,
        existing: Any = _MISSING,
        key: str = "",
    ) -> Any:
        """
        Coerce raw string environment variable based on the declared type of `existing` (Decision D-8).
        When no typed default exists, strings are preserved without blind numeric/boolean coercion.
        """
        if (existing is not _MISSING and isinstance(existing, bool)) or key in (
            "app.debug",
            "debug",
        ):
            return val.strip().lower() in ("true", "1", "yes", "on")
        if existing is not _MISSING and existing is not None:
            if isinstance(existing, int):
                try:
                    return int(val)
                except ValueError as exc:
                    raise ConfigurationError(
                        f"Configuration key '{key}' expects an integer, got '{val}'"
                    ) from exc
            if isinstance(existing, float):
                try:
                    res = float(val)
                    if math.isfinite(res):
                        return res
                    raise ConfigurationError(
                        f"Configuration key '{key}' expects a finite float, got '{val}'"
                    )
                except ValueError as exc:
                    raise ConfigurationError(
                        f"Configuration key '{key}' expects a float, got '{val}'"
                    ) from exc
            if isinstance(existing, list):
                stripped = val.strip()
                if not stripped:
                    empty_list: list[object] = []
                    return empty_list
                if stripped.startswith("[") and stripped.endswith("]"):
                    try:
                        parsed = json.loads(stripped)
                    except (json.JSONDecodeError, ValueError) as exc:
                        raise ConfigurationError(
                            f"Configuration key '{key}' contains malformed JSON: '{val}'"
                        ) from exc
                    if not isinstance(parsed, list):
                        raise ConfigurationError(
                            f"Configuration key '{key}' expects a list, got '{val}'"
                        )
                    return parsed
                return [item.strip() for item in stripped.split(",") if item.strip()]

        # JSON arrays / objects
        if (val.startswith("{") and val.endswith("}")) or (
            val.startswith("[") and val.endswith("]")
        ):
            try:
                return json.loads(val)
            except (json.JSONDecodeError, ValueError) as exc:
                raise ConfigurationError(
                    f"Configuration key '{key}' contains malformed JSON: '{val}'"
                ) from exc

        return val

    @classmethod
    def _get_from_dict(
        cls,
        data: dict[str, Any],
        key: str,
        default: Any = _MISSING,
    ) -> Any:
        if not key:
            return default
        keys = key.split(".")
        current: Any = data
        for k in keys:
            if not k:
                return default
            if isinstance(current, dict) and k in current:
                current = current[k]
            else:
                return default
        return current

    @classmethod
    def _set_in_dict(cls, data: dict[str, Any], key: str, value: Any) -> None:
        if not key:
            return
        keys = key.split(".")
        if any(not k for k in keys):
            return
        current = data
        for k in keys[:-1]:
            if k not in current or not isinstance(current[k], dict):
                current[k] = {}
            current = current[k]
        current[keys[-1]] = value

    def get(self, key: str, default: Any = None) -> Any:
        """
        Retrieve a configuration value using dot notation.
        Distinguishes a missing key (returns `default`) from an explicit `None` value (returns `None`).
        """
        val = self._get_from_dict(self._data, key, _MISSING)
        return default if val is _MISSING else val

    def set(self, key: str, value: Any) -> None:
        """Set a configuration value using dot notation."""
        self._set_in_dict(self._data, key, value)

    def has(self, key: str) -> bool:
        """Check if a configuration key exists."""
        return self._get_from_dict(self._data, key, _MISSING) is not _MISSING

    def all(self) -> dict[str, Any]:
        """Return a deep copy of the complete configuration dictionary."""
        return copy.deepcopy(self._data)

    def __getitem__(self, key: str) -> Any:
        if not self.has(key):
            raise KeyError(key)
        return self.get(key)

    def __setitem__(self, key: str, value: Any) -> None:
        self.set(key, value)

    def __contains__(self, key: str) -> bool:
        return self.has(key)

    def __call__(self, key: str | None = None, default: Any = None) -> Any:
        if key is None:
            return self
        return self.get(key, default)

    def dump_cache(
        self,
        cache_path: str | Path = "bootstrap/cache/config.json",
    ) -> Path:
        """Atomically serialize configuration data to JSON cache with owner-only permissions."""
        _validate_cache_serializable(self._data)
        target = Path(cache_path)
        target.parent.mkdir(parents=True, exist_ok=True)
        serialized = json.dumps(self._data, indent=2, default=str)
        fd, tmp_name = tempfile.mkstemp(
            prefix=".config_",
            suffix=".tmp",
            dir=str(target.parent),
        )
        tmp_path = Path(tmp_name)
        try:
            with os.fdopen(fd, "w", encoding="utf-8") as handle:
                handle.write(serialized)
                handle.flush()
            try:
                os.chmod(tmp_path, 0o600)
            except OSError:
                pass
            os.replace(tmp_path, target)
        except Exception:
            try:
                tmp_path.unlink(missing_ok=True)
            except OSError:
                pass
            raise
        return target

    @classmethod
    def clear_cache(
        cls,
        cache_path: str | Path = "bootstrap/cache/config.json",
    ) -> bool:
        """Delete serialized configuration cache file."""
        target = Path(cache_path)
        if target.is_file():
            target.unlink()
            return True
        return False


__all__ = ["Config", "ConfigurationError", "env", "env_bool"]
