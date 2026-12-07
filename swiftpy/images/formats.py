"""
Canonical image format specifications and pure-Python CSS/hex color parsing.
"""

from __future__ import annotations

import math
import re
from dataclasses import dataclass
from typing import Final, Literal

from swiftpy.images.exceptions import ImageFormatError

type RgbaColor = tuple[int, int, int, int]
type ColorValue = RgbaColor | Literal["dominant"] | None

_HEX_COLOR_RE: Final[re.Pattern[str]] = re.compile(r"^#([0-9a-fA-F]+)$")
_RGB_FUNC_RE: Final[re.Pattern[str]] = re.compile(
    r"^rgba?\(\s*([^,]+)\s*,\s*([^,]+)\s*,\s*([^,]+)(?:\s*,\s*([^,]+))?\s*\)$",
    re.IGNORECASE,
)

_NAMED_COLORS: Final[dict[str, RgbaColor]] = {
    "transparent": (0, 0, 0, 0),
    "black": (0, 0, 0, 255),
    "white": (255, 255, 255, 255),
    "red": (255, 0, 0, 255),
    "green": (0, 128, 0, 255),
    "lime": (0, 255, 0, 255),
    "blue": (0, 0, 255, 255),
    "yellow": (255, 255, 0, 255),
    "cyan": (0, 255, 255, 255),
    "aqua": (0, 255, 255, 255),
    "magenta": (255, 0, 255, 255),
    "fuchsia": (255, 0, 255, 255),
    "gray": (128, 128, 128, 255),
    "grey": (128, 128, 128, 255),
    "silver": (192, 192, 192, 255),
    "maroon": (128, 0, 0, 255),
    "olive": (128, 128, 0, 255),
    "teal": (0, 128, 128, 255),
    "navy": (0, 0, 128, 255),
    "purple": (128, 0, 128, 255),
    "orange": (255, 165, 0, 255),
    "pink": (255, 192, 203, 255),
    "brown": (165, 42, 42, 255),
}


@dataclass(frozen=True, slots=True)
class ImageFormatSpec:
    """Canonical specification for an encoded image output format."""

    canonical: str
    pillow_format: str
    mime_type: str
    extension: str
    supports_quality: bool
    supports_alpha: bool


_WEBP_SPEC: Final[ImageFormatSpec] = ImageFormatSpec(
    canonical="webp",
    pillow_format="WEBP",
    mime_type="image/webp",
    extension="webp",
    supports_quality=True,
    supports_alpha=True,
)
_JPEG_SPEC: Final[ImageFormatSpec] = ImageFormatSpec(
    canonical="jpeg",
    pillow_format="JPEG",
    mime_type="image/jpeg",
    extension="jpg",
    supports_quality=True,
    supports_alpha=False,
)
_PNG_SPEC: Final[ImageFormatSpec] = ImageFormatSpec(
    canonical="png",
    pillow_format="PNG",
    mime_type="image/png",
    extension="png",
    supports_quality=False,
    supports_alpha=True,
)
_GIF_SPEC: Final[ImageFormatSpec] = ImageFormatSpec(
    canonical="gif",
    pillow_format="GIF",
    mime_type="image/gif",
    extension="gif",
    supports_quality=False,
    supports_alpha=True,
)
_AVIF_SPEC: Final[ImageFormatSpec] = ImageFormatSpec(
    canonical="avif",
    pillow_format="AVIF",
    mime_type="image/avif",
    extension="avif",
    supports_quality=True,
    supports_alpha=True,
)
_BMP_SPEC: Final[ImageFormatSpec] = ImageFormatSpec(
    canonical="bmp",
    pillow_format="BMP",
    mime_type="image/bmp",
    extension="bmp",
    supports_quality=False,
    supports_alpha=False,
)
_TIFF_SPEC: Final[ImageFormatSpec] = ImageFormatSpec(
    canonical="tiff",
    pillow_format="TIFF",
    mime_type="image/tiff",
    extension="tiff",
    supports_quality=False,
    supports_alpha=True,
)
_ICO_SPEC: Final[ImageFormatSpec] = ImageFormatSpec(
    canonical="ico",
    pillow_format="ICO",
    mime_type="image/x-icon",
    extension="ico",
    supports_quality=False,
    supports_alpha=True,
)

OUTPUT_FORMATS: Final[dict[str, ImageFormatSpec]] = {
    "webp": _WEBP_SPEC,
    "jpg": _JPEG_SPEC,
    "jpeg": _JPEG_SPEC,
    "jpe": _JPEG_SPEC,
    "png": _PNG_SPEC,
    "gif": _GIF_SPEC,
    "avif": _AVIF_SPEC,
    "bmp": _BMP_SPEC,
}

_SOURCE_FORMAT_FALLBACKS: Final[dict[str, ImageFormatSpec]] = {
    **OUTPUT_FORMATS,
    "mpo": _JPEG_SPEC,
    "tiff": _TIFF_SPEC,
    "tif": _TIFF_SPEC,
    "ico": _ICO_SPEC,
    "dib": _BMP_SPEC,
}


def normalize_format(fmt: str) -> ImageFormatSpec:
    """Resolve a user-supplied output image format name or extension to its canonical spec."""
    if not isinstance(fmt, str):
        raise TypeError(f"Image format must be a str, got {type(fmt).__name__}.")
    cleaned = fmt.strip().lstrip(".").lower()
    spec = OUTPUT_FORMATS.get(cleaned)
    if spec is None:
        raise ImageFormatError(
            f"Unsupported image output format {fmt!r}. "
            "Supported formats: webp, jpg, jpeg, png, gif, avif, bmp."
        )
    return spec


def resolve_output_format(
    target_format: ImageFormatSpec | None,
    original_format: str | None,
) -> ImageFormatSpec:
    """Resolve the effective output format spec from explicit target or decoded source format."""
    if target_format is not None:
        return target_format
    if original_format:
        mapped = _SOURCE_FORMAT_FALLBACKS.get(original_format.strip().lower())
        if mapped is not None:
            return mapped
    return _PNG_SPEC


def _parse_channel_int(raw: str, *, full_expr: str) -> int:
    try:
        val = int(raw.strip())
    except ValueError as exc:
        raise ValueError(f"Invalid RGB channel in color {full_expr!r}.") from exc
    if val < 0 or val > 255:
        raise ValueError(f"RGB channel value {val} out of range 0..255 in {full_expr!r}.")
    return val


def parse_background_color(background: str | None) -> ColorValue:
    """
    Parse an optional background color string into ``'dominant'``, RGBA tuple, or ``None``.
    Supports ``'dominant'``, ``'transparent'``, CSS basic named colors, hex (``#RGB``, ``#RGBA``,
    ``#RRGGBB``, ``#RRGGBBAA``), and ``rgb(...)`` / ``rgba(...)``.
    """
    if background is None:
        return None
    if not isinstance(background, str):
        raise TypeError(
            f"Background color must be a str or None, got {type(background).__name__}."
        )
    cleaned = background.strip()
    if not cleaned:
        raise ValueError("Background color string must not be empty.")

    lowered = cleaned.lower()
    if lowered == "dominant":
        return "dominant"
    named = _NAMED_COLORS.get(lowered)
    if named is not None:
        return named

    hex_match = _HEX_COLOR_RE.fullmatch(cleaned)
    if hex_match is not None:
        digits = hex_match.group(1)
        if len(digits) == 3:
            r, g, b = (int(ch * 2, 16) for ch in digits)
            return (r, g, b, 255)
        if len(digits) == 4:
            r, g, b, a = (int(ch * 2, 16) for ch in digits)
            return (r, g, b, a)
        if len(digits) == 6:
            return (
                int(digits[0:2], 16),
                int(digits[2:4], 16),
                int(digits[4:6], 16),
                255,
            )
        if len(digits) == 8:
            return (
                int(digits[0:2], 16),
                int(digits[2:4], 16),
                int(digits[4:6], 16),
                int(digits[6:8], 16),
            )
        raise ValueError(f"Invalid hex color {background!r}.")

    rgb_match = _RGB_FUNC_RE.fullmatch(cleaned)
    if rgb_match is not None:
        is_rgba = lowered.startswith("rgba(")
        raw_alpha = rgb_match.group(4)
        if is_rgba and raw_alpha is None:
            raise ValueError(f"rgba() requires 4 components in {background!r}.")
        if not is_rgba and raw_alpha is not None:
            raise ValueError(f"rgb() accepts 3 components in {background!r}.")
        r = _parse_channel_int(rgb_match.group(1), full_expr=background)
        g = _parse_channel_int(rgb_match.group(2), full_expr=background)
        b = _parse_channel_int(rgb_match.group(3), full_expr=background)
        if raw_alpha is None:
            return (r, g, b, 255)
        try:
            alpha_float = float(raw_alpha.strip())
        except ValueError as exc:
            raise ValueError(f"Invalid alpha value in color {background!r}.") from exc
        if not math.isfinite(alpha_float) or alpha_float < 0.0 or alpha_float > 1.0:
            raise ValueError(
                f"Alpha value must be between 0.0 and 1.0 in color {background!r}."
            )
        return (r, g, b, round(alpha_float * 255))

    raise ValueError(f"Unsupported background color {background!r}.")


__all__ = [
    "OUTPUT_FORMATS",
    "ColorValue",
    "ImageFormatSpec",
    "RgbaColor",
    "normalize_format",
    "parse_background_color",
    "resolve_output_format",
]
