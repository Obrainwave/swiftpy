"""
Abstract driver protocol and encoded image payload contract.
"""

from __future__ import annotations

from dataclasses import dataclass
from typing import Protocol

from swiftpy.images.formats import ImageFormatSpec
from swiftpy.images.pipeline import ImageOperation


@dataclass(frozen=True, slots=True)
class EncodedImageResult:
    """Result produced by executing an image transformation pipeline and encoding once."""

    data: bytes
    width: int
    height: int
    format_name: str
    mime_type: str
    extension: str


class ImageDriver(Protocol):
    """Protocol implemented by synchronous CPU image processing backends."""

    def process(
        self,
        raw_bytes: bytes,
        *,
        operations: tuple[ImageOperation, ...],
        target_format: ImageFormatSpec | None,
        quality: int | None,
        default_quality: int,
        max_pixels: int,
        max_dimension: int,
    ) -> EncodedImageResult: ...

    def extract_dominant_color(
        self,
        raw_bytes: bytes,
        *,
        max_pixels: int,
    ) -> str: ...


__all__ = [
    "EncodedImageResult",
    "ImageDriver",
]
