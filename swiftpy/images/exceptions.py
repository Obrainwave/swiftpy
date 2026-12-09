"""
Exceptions for SwiftPY's fluent image manipulation subsystem.
"""

from __future__ import annotations


class ImageException(Exception):
    """Base exception for all SwiftPY image operations."""


class ImageDependencyError(ImageException, ImportError):
    """Raised when the Pillow imaging backend is not available in the runtime environment."""


class ImageSourceError(ImageException):
    """Raised when an image source cannot be loaded or read."""


class ImageDecodeError(ImageException):
    """Raised when raw bytes or Base64 data cannot be decoded as a supported raster image."""


class ImageFormatError(ImageException, ValueError):
    """Raised when an image format or encoder capability is invalid or unsupported."""


class ImageOperationError(ImageException, ValueError):
    """Raised when a transformation cannot be applied to the current image."""


class ImageSecurityError(ImageException):
    """Raised when an image violates pixel, dimension, size, or SSRF security bounds."""


__all__ = [
    "ImageDecodeError",
    "ImageDependencyError",
    "ImageException",
    "ImageFormatError",
    "ImageOperationError",
    "ImageSecurityError",
    "ImageSourceError",
]
