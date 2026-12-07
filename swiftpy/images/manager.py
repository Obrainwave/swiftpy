"""
Container-scoped configuration and driver manager for SwiftPY's image subsystem.
"""

from __future__ import annotations

import math
from collections.abc import Mapping
from typing import Any, ClassVar, Final

from swiftpy.core.config import Config, ConfigurationError
from swiftpy.core.container import get_container
from swiftpy.images.drivers.base import ImageDriver
from swiftpy.images.drivers.pillow import PillowImageDriver

DEFAULT_MAX_PIXELS: Final[int] = 25_000_000
DEFAULT_MAX_DIMENSION: Final[int] = 16_384
DEFAULT_MAX_INPUT_BYTES: Final[int] = 25 * 1024 * 1024
DEFAULT_QUALITY: Final[int] = 85
DEFAULT_URL_TIMEOUT: Final[float] = 15.0
DEFAULT_ALLOW_PRIVATE_URLS: Final[bool] = False
DEFAULT_MAX_URL_REDIRECTS: Final[int] = 5


def _parse_positive_int(raw: object, *, key: str, default: int) -> int:
    if raw is None or (isinstance(raw, str) and not raw.strip()):
        return default
    if isinstance(raw, bool):
        raise ConfigurationError(f"Invalid {key}: expected integer, got bool.")
    try:
        parsed = int(raw) if isinstance(raw, (int, str)) else None
    except ValueError as exc:
        raise ConfigurationError(f"Invalid {key}: {raw!r}.") from exc
    if parsed is None or parsed < 1:
        raise ConfigurationError(f"Invalid {key}: expected positive integer, got {raw!r}.")
    return parsed


def _parse_non_negative_int(raw: object, *, key: str, default: int) -> int:
    if raw is None or (isinstance(raw, str) and not raw.strip()):
        return default
    if isinstance(raw, bool):
        raise ConfigurationError(f"Invalid {key}: expected integer, got bool.")
    try:
        parsed = int(raw) if isinstance(raw, (int, str)) else None
    except ValueError as exc:
        raise ConfigurationError(f"Invalid {key}: {raw!r}.") from exc
    if parsed is None or parsed < 0:
        raise ConfigurationError(
            f"Invalid {key}: expected non-negative integer, got {raw!r}."
        )
    return parsed


def _parse_positive_float(raw: object, *, key: str, default: float) -> float:
    if raw is None or (isinstance(raw, str) and not raw.strip()):
        return default
    if isinstance(raw, bool):
        raise ConfigurationError(f"Invalid {key}: expected number, got bool.")
    try:
        parsed = float(raw) if isinstance(raw, (int, float, str)) else None
    except ValueError as exc:
        raise ConfigurationError(f"Invalid {key}: {raw!r}.") from exc
    if parsed is None or not math.isfinite(parsed) or parsed <= 0.0:
        raise ConfigurationError(
            f"Invalid {key}: expected finite positive number, got {raw!r}."
        )
    return parsed


def _parse_bool(raw: object, *, key: str, default: bool) -> bool:
    if raw is None:
        return default
    if isinstance(raw, bool):
        return raw
    if isinstance(raw, str):
        low = raw.strip().lower()
        if low in {"1", "true", "on", "yes"}:
            return True
        if low in {"0", "false", "off", "no", ""}:
            return False
    raise ConfigurationError(f"Invalid {key}: expected boolean, got {raw!r}.")


class ImageManager:
    """
    Container-scoped manager holding image limits, URL policy, and registered drivers.
    """

    _instance: ClassVar[ImageManager | None] = None

    def __init__(self, config: Config | None = None) -> None:
        resolved_cfg = config
        if resolved_cfg is None:
            try:
                container = get_container()
                if container.has(Config):
                    resolved_cfg = container.resolve(Config)
            except RuntimeError:
                resolved_cfg = None

        raw_section: Any = resolved_cfg.get("images") if resolved_cfg is not None else None
        settings: Mapping[str, Any] = (
            raw_section if isinstance(raw_section, Mapping) else {}
        )

        raw_driver = settings.get("driver", "pillow")
        if not isinstance(raw_driver, str) or not raw_driver.strip():
            raise ConfigurationError(
                f"Invalid images.driver: expected non-empty string, got {raw_driver!r}."
            )
        self.driver_name: str = raw_driver.strip().lower()
        self.max_pixels: int = _parse_positive_int(
            settings.get("max_pixels"),
            key="images.max_pixels",
            default=DEFAULT_MAX_PIXELS,
        )
        self.max_dimension: int = _parse_positive_int(
            settings.get("max_dimension"),
            key="images.max_dimension",
            default=DEFAULT_MAX_DIMENSION,
        )
        self.max_input_bytes: int = _parse_positive_int(
            settings.get("max_input_bytes"),
            key="images.max_input_bytes",
            default=DEFAULT_MAX_INPUT_BYTES,
        )
        quality = _parse_positive_int(
            settings.get("default_quality"),
            key="images.default_quality",
            default=DEFAULT_QUALITY,
        )
        if quality > 100:
            raise ConfigurationError(
                f"Invalid images.default_quality: expected 1..100, got {quality}."
            )
        self.default_quality: int = quality
        self.url_timeout: float = _parse_positive_float(
            settings.get("url_timeout"),
            key="images.url_timeout",
            default=DEFAULT_URL_TIMEOUT,
        )
        self.allow_private_urls: bool = _parse_bool(
            settings.get("allow_private_urls"),
            key="images.allow_private_urls",
            default=DEFAULT_ALLOW_PRIVATE_URLS,
        )
        self.max_url_redirects: int = _parse_non_negative_int(
            settings.get("max_url_redirects"),
            key="images.max_url_redirects",
            default=DEFAULT_MAX_URL_REDIRECTS,
        )
        self._drivers: dict[str, ImageDriver] = {
            "pillow": PillowImageDriver(),
        }
        if self.driver_name not in self._drivers:
            raise ConfigurationError(
                f"Unsupported images.driver {self.driver_name!r}."
            )

    @classmethod
    def get_instance(cls) -> ImageManager:
        """Resolve the container-bound ``ImageManager`` or fall back for standalone scripts."""
        try:
            container = get_container()
            if container.has(cls):
                return container.resolve(cls)
        except RuntimeError:
            pass
        if cls._instance is None:
            cls._instance = cls()
        return cls._instance

    @classmethod
    def set_instance(cls, manager: ImageManager | None) -> None:
        """Override or clear the standalone fallback ``ImageManager`` instance."""
        cls._instance = manager

    def driver(self, name: str | None = None) -> ImageDriver:
        """Return the active or explicitly named ``ImageDriver`` backend."""
        key = (name or self.driver_name).strip().lower()
        drv = self._drivers.get(key)
        if drv is None:
            raise ValueError(f"Unsupported image driver {key!r}.")
        return drv

    def extend(self, name: str, driver: ImageDriver) -> None:
        """Register or replace an ``ImageDriver`` implementation on this manager."""
        if not isinstance(name, str) or not name.strip():
            raise ValueError("Image driver name must be a non-empty string.")
        self._drivers[name.strip().lower()] = driver


__all__ = [
    "DEFAULT_ALLOW_PRIVATE_URLS",
    "DEFAULT_MAX_DIMENSION",
    "DEFAULT_MAX_INPUT_BYTES",
    "DEFAULT_MAX_PIXELS",
    "DEFAULT_MAX_URL_REDIRECTS",
    "DEFAULT_QUALITY",
    "DEFAULT_URL_TIMEOUT",
    "ImageManager",
]
