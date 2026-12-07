"""
Immutable transformation operation descriptors and eager argument validators.
"""

from __future__ import annotations

import math
from dataclasses import dataclass
from typing import Final, Literal

from swiftpy.images.formats import ColorValue

MAX_PIPELINE_OPERATIONS: Final[int] = 64


@dataclass(frozen=True, slots=True)
class ResizeOp:
    """Resize image to exact dimensions or proportionally when one dimension is omitted."""

    width: int | None
    height: int | None


@dataclass(frozen=True, slots=True)
class ScaleOp:
    """Proportionally scale image down to fit bounds without ever upscaling."""

    width: int | None
    height: int | None


@dataclass(frozen=True, slots=True)
class CoverOp:
    """Resize and center-crop image to completely cover target dimensions."""

    width: int
    height: int


@dataclass(frozen=True, slots=True)
class ContainOp:
    """Resize proportionally within target dimensions and pad empty space."""

    width: int
    height: int
    background: ColorValue


@dataclass(frozen=True, slots=True)
class CropOp:
    """Extract rectangular region starting at ``(x, y)``."""

    width: int
    height: int
    x: int
    y: int


@dataclass(frozen=True, slots=True)
class OrientOp:
    """Transpose image according to EXIF Orientation metadata."""


@dataclass(frozen=True, slots=True)
class RotateOp:
    """Rotate image clockwise by ``angle`` degrees."""

    angle: float
    background: ColorValue


@dataclass(frozen=True, slots=True)
class BlurOp:
    """Apply Gaussian blur with intensity ``0..100``."""

    amount: float


@dataclass(frozen=True, slots=True)
class GrayscaleOp:
    """Convert image colors to grayscale while preserving alpha when present."""


@dataclass(frozen=True, slots=True)
class SharpenOp:
    """Apply sharpening filter with intensity ``0..100``."""

    amount: float


@dataclass(frozen=True, slots=True)
class FlipOp:
    """Mirror image vertically or horizontally."""

    axis: Literal["vertical", "horizontal"]


type ImageOperation = (
    ResizeOp
    | ScaleOp
    | CoverOp
    | ContainOp
    | CropOp
    | OrientOp
    | RotateOp
    | BlurOp
    | GrayscaleOp
    | SharpenOp
    | FlipOp
)


def validate_positive_int(value: object, *, label: str) -> int:
    """Validate that ``value`` is a positive ``int`` (excluding ``bool``)."""
    if isinstance(value, bool) or not isinstance(value, int):
        raise TypeError(f"{label} must be an int, got {type(value).__name__}.")
    if value < 1:
        raise ValueError(f"{label} must be at least 1, got {value}.")
    return value


def validate_non_negative_int(value: object, *, label: str) -> int:
    """Validate that ``value`` is a non-negative ``int`` (excluding ``bool``)."""
    if isinstance(value, bool) or not isinstance(value, int):
        raise TypeError(f"{label} must be an int, got {type(value).__name__}.")
    if value < 0:
        raise ValueError(f"{label} must be non-negative, got {value}.")
    return value


def validate_finite_number(value: object, *, label: str) -> float:
    """Validate that ``value`` is a finite ``int`` or ``float`` (excluding ``bool``)."""
    if isinstance(value, bool) or not isinstance(value, (int, float)):
        raise TypeError(f"{label} must be a number, got {type(value).__name__}.")
    parsed = float(value)
    if not math.isfinite(parsed):
        raise ValueError(f"{label} must be finite, got {value!r}.")
    return parsed


def validate_amount_0_100(value: object, *, label: str) -> float:
    """Validate filter strength within inclusive ``0..100`` range."""
    parsed = validate_finite_number(value, label=label)
    if parsed < 0.0 or parsed > 100.0:
        raise ValueError(f"{label} must be between 0 and 100, got {value!r}.")
    return parsed


def clamp_quality(value: object) -> int:
    """Validate ``int`` quality (excluding ``bool``) and clamp to inclusive ``1..100``."""
    if isinstance(value, bool) or not isinstance(value, int):
        raise TypeError(f"quality must be an int, got {type(value).__name__}.")
    return max(1, min(100, value))


__all__ = [
    "MAX_PIPELINE_OPERATIONS",
    "BlurOp",
    "ContainOp",
    "CoverOp",
    "CropOp",
    "FlipOp",
    "GrayscaleOp",
    "ImageOperation",
    "OrientOp",
    "ResizeOp",
    "RotateOp",
    "ScaleOp",
    "SharpenOp",
    "clamp_quality",
    "validate_amount_0_100",
    "validate_finite_number",
    "validate_non_negative_int",
    "validate_positive_int",
]
