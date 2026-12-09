"""
Pillow-backed image processing driver for SwiftPY.
"""

from __future__ import annotations

import io
import math
import warnings
from typing import TYPE_CHECKING, Any, Final

from swiftpy.images.drivers.base import EncodedImageResult
from swiftpy.images.exceptions import (
    ImageDecodeError,
    ImageDependencyError,
    ImageFormatError,
    ImageOperationError,
    ImageSecurityError,
)
from swiftpy.images.formats import ImageFormatSpec, RgbaColor, resolve_output_format
from swiftpy.images.pipeline import (
    BlurOp,
    ContainOp,
    CoverOp,
    CropOp,
    FlipOp,
    GrayscaleOp,
    ImageOperation,
    OrientOp,
    ResizeOp,
    RotateOp,
    ScaleOp,
    SharpenOp,
)

if TYPE_CHECKING:
    from PIL.Image import Image as PilImage

_INSTALL_HINT: Final[str] = (
    "Pillow is required for image processing. Upgrade to swiftpy-framework>=0.5.2 "
    'or install Pillow with: pip install "pillow>=11.3.0"'
)
_ALPHA_MODES: Final[frozenset[str]] = frozenset({"RGBA", "LA", "PA", "RGBa", "La"})

_PIL_AVAILABLE: bool
_DECOMPRESSION_BOMB_ERRORS: tuple[type[BaseException], ...]
_DECOMPRESSION_BOMB_WARNINGS: tuple[type[Warning], ...]
_DECODE_ERRORS: tuple[type[BaseException], ...]

try:
    from PIL import Image as _pil_image
    from PIL import ImageFilter as _pil_filter
    from PIL import ImageOps as _pil_ops
    from PIL import UnidentifiedImageError as _pil_unidentified
    from PIL import features as _pil_features

    _PIL_AVAILABLE = True
    _DECOMPRESSION_BOMB_ERRORS = (_pil_image.DecompressionBombError,)
    _DECOMPRESSION_BOMB_WARNINGS = (_pil_image.DecompressionBombWarning,)
    _DECODE_ERRORS = (_pil_unidentified, OSError, ValueError, SyntaxError)
except ImportError:
    _PIL_AVAILABLE = False
    _DECOMPRESSION_BOMB_ERRORS = ()
    _DECOMPRESSION_BOMB_WARNINGS = ()
    _DECODE_ERRORS = (OSError, ValueError, SyntaxError)


def _ensure_pillow_available() -> None:
    if not _PIL_AVAILABLE:
        raise ImageDependencyError(_INSTALL_HINT)


def _has_alpha(img: PilImage) -> bool:
    return img.mode in _ALPHA_MODES or ("transparency" in img.info)


def _check_bounds(
    width: int,
    height: int,
    *,
    max_pixels: int,
    max_dimension: int,
) -> None:
    if width <= 0 or height <= 0:
        raise ImageDecodeError(
            f"Image has invalid dimensions ({width}x{height})."
        )
    if width > max_dimension or height > max_dimension:
        raise ImageSecurityError(
            f"Image dimensions {width}x{height} exceed maximum allowed dimension of {max_dimension}px."
        )
    if width * height > max_pixels:
        raise ImageSecurityError(
            f"Image pixel count ({width * height}) exceeds maximum allowed limit of {max_pixels}."
        )


def _open_decoded_image(
    raw_bytes: bytes,
    *,
    max_pixels: int,
    max_dimension: int | None = None,
) -> tuple[PilImage, str]:
    """Decode raw bytes safely, enforcing pixel and dimension limits before allocating buffers."""
    if not raw_bytes:
        raise ImageDecodeError("Image payload is empty.")
    stream = io.BytesIO(raw_bytes)
    opened: PilImage | None = None
    try:
        with warnings.catch_warnings():
            for warn_cls in _DECOMPRESSION_BOMB_WARNINGS:
                warnings.simplefilter("ignore", warn_cls)
            opened = _pil_image.open(stream)
        width, height = opened.size
        if max_dimension is not None:
            _check_bounds(
                width, height, max_pixels=max_pixels, max_dimension=max_dimension
            )
        else:
            if width <= 0 or height <= 0:
                raise ImageDecodeError(
                    f"Image has invalid dimensions ({width}x{height})."
                )
            if width * height > max_pixels:
                raise ImageSecurityError(
                    f"Image pixel count ({width * height}) exceeds maximum allowed limit of {max_pixels}."
                )
        original_format = (opened.format or "").lower()
        opened.load()
        copied = opened.copy()
        copied.info = dict(opened.info)
        return copied, original_format
    except (ImageDecodeError, ImageSecurityError):
        raise
    except _DECOMPRESSION_BOMB_ERRORS as exc:
        raise ImageSecurityError(
            f"Image exceeds safe decompression pixel bounds: {exc}"
        ) from exc
    except _DECODE_ERRORS as exc:
        raise ImageDecodeError(f"Failed to decode image data: {exc}") from exc
    finally:
        if opened is not None:
            opened.close()


def _dominant_rgba(img: PilImage) -> RgbaColor:
    """Compute deterministic opaque dominant RGBA color using 64x64 median-cut quantization."""
    cur_w, cur_h = img.size
    ratio = min(1.0, 64.0 / max(1, cur_w), 64.0 / max(1, cur_h))
    thumb_w = max(1, round(cur_w * ratio))
    thumb_h = max(1, round(cur_h * ratio))

    small: PilImage
    if thumb_w < cur_w or thumb_h < cur_h:
        resample = (
            _pil_image.Resampling.NEAREST
            if img.mode in {"P", "1"}
            else _pil_image.Resampling.BILINEAR
        )
        small = img.resize((thumb_w, thumb_h), resample=resample)
    else:
        small = img

    rgba = small if small.mode == "RGBA" else small.convert("RGBA")
    try:
        pixel_bytes = rgba.tobytes()
        opaque_rgb = bytearray()
        for idx in range(0, len(pixel_bytes), 4):
            if pixel_bytes[idx + 3] >= 128:
                opaque_rgb.extend(pixel_bytes[idx : idx + 3])
        opaque_count = len(opaque_rgb) // 3
        if opaque_count == 0:
            return (0, 0, 0, 255)
        compact = _pil_image.frombytes("RGB", (opaque_count, 1), bytes(opaque_rgb))
        try:
            quantized = compact.quantize(
                colors=8, method=_pil_image.Quantize.MEDIANCUT
            )
            try:
                colors = quantized.getcolors(maxcolors=8) or []
                palette = quantized.getpalette() or []
                if not colors or len(palette) < 3:
                    return (opaque_rgb[0], opaque_rgb[1], opaque_rgb[2], 255)
                _, best_idx_raw = max(colors, key=lambda entry: entry[0])
                if isinstance(best_idx_raw, (int, float)):
                    best_idx = int(best_idx_raw)
                elif isinstance(best_idx_raw, tuple) and best_idx_raw:
                    best_idx = best_idx_raw[0]
                else:
                    return (opaque_rgb[0], opaque_rgb[1], opaque_rgb[2], 255)
                base = best_idx * 3
                if base + 2 >= len(palette):
                    return (opaque_rgb[0], opaque_rgb[1], opaque_rgb[2], 255)
                return (palette[base], palette[base + 1], palette[base + 2], 255)
            finally:
                quantized.close()
        finally:
            compact.close()
    finally:
        if rgba is not small:
            rgba.close()
        if small is not img:
            small.close()


def _to_working_mode(img: PilImage, *, preserve_alpha: bool = True) -> PilImage:
    """Convert palette or 1-bit modes to RGB/RGBA before resampling or filtering."""
    if img.mode in {"RGB", "RGBA", "L", "LA"}:
        return img
    if preserve_alpha and _has_alpha(img):
        return img.convert("RGBA")
    return img.convert("RGB")


def _apply_operation(
    current: PilImage,
    op: ImageOperation,
    *,
    max_pixels: int,
    max_dimension: int,
) -> PilImage:
    cur_w, cur_h = current.size

    if isinstance(op, OrientOp):
        transposed = _pil_ops.exif_transpose(current, in_place=False)
        return transposed if transposed is not None else current

    if isinstance(op, FlipOp):
        if op.axis == "vertical":
            return current.transpose(_pil_image.Transpose.FLIP_TOP_BOTTOM)
        return current.transpose(_pil_image.Transpose.FLIP_LEFT_RIGHT)

    if isinstance(op, GrayscaleOp):
        if _has_alpha(current):
            rgba = current if current.mode == "RGBA" else current.convert("RGBA")
            try:
                alpha = rgba.getchannel("A")
                gray = _pil_ops.grayscale(rgba)
                try:
                    result = gray.copy()
                    result.putalpha(alpha)
                    return result
                finally:
                    alpha.close()
                    gray.close()
            finally:
                if rgba is not current:
                    rgba.close()
        return _pil_ops.grayscale(current)

    if isinstance(op, ResizeOp):
        if op.width is not None and op.height is not None:
            target_w, target_h = op.width, op.height
        elif op.width is not None:
            target_w = op.width
            target_h = max(1, round(cur_h * (op.width / cur_w)))
        elif op.height is not None:
            target_h = op.height
            target_w = max(1, round(cur_w * (op.height / cur_h)))
        else:
            raise ImageOperationError("resize() requires at least one dimension.")
        _check_bounds(
            target_w, target_h, max_pixels=max_pixels, max_dimension=max_dimension
        )
        working = _to_working_mode(current)
        try:
            return working.resize(
                (target_w, target_h), resample=_pil_image.Resampling.LANCZOS
            )
        finally:
            if working is not current:
                working.close()

    if isinstance(op, ScaleOp):
        factors: list[float] = []
        if op.width is not None:
            factors.append(op.width / cur_w)
        if op.height is not None:
            factors.append(op.height / cur_h)
        ratio = min(1.0, *factors)
        if ratio >= 1.0:
            return current
        target_w = max(1, round(cur_w * ratio))
        target_h = max(1, round(cur_h * ratio))
        _check_bounds(
            target_w, target_h, max_pixels=max_pixels, max_dimension=max_dimension
        )
        working = _to_working_mode(current)
        try:
            return working.resize(
                (target_w, target_h), resample=_pil_image.Resampling.LANCZOS
            )
        finally:
            if working is not current:
                working.close()

    if isinstance(op, CoverOp):
        _check_bounds(
            op.width, op.height, max_pixels=max_pixels, max_dimension=max_dimension
        )
        working = _to_working_mode(current)
        try:
            return _pil_ops.fit(
                working,
                (op.width, op.height),
                method=_pil_image.Resampling.LANCZOS,
                centering=(0.5, 0.5),
            )
        finally:
            if working is not current:
                working.close()

    if isinstance(op, ContainOp):
        _check_bounds(
            op.width, op.height, max_pixels=max_pixels, max_dimension=max_dimension
        )
        ratio = min(op.width / cur_w, op.height / cur_h)
        fit_w = max(1, min(op.width, round(cur_w * ratio)))
        fit_h = max(1, min(op.height, round(cur_h * ratio)))

        if op.background == "dominant":
            bg_rgba: RgbaColor = _dominant_rgba(current)
        elif op.background is None:
            bg_rgba = (0, 0, 0, 0)
        else:
            bg_rgba = op.background

        working = _to_working_mode(current)
        try:
            resized = working.resize(
                (fit_w, fit_h), resample=_pil_image.Resampling.LANCZOS
            )
            try:
                fg_rgba = (
                    resized if resized.mode == "RGBA" else resized.convert("RGBA")
                )
                try:
                    canvas = _pil_image.new("RGBA", (op.width, op.height), bg_rgba)
                    offset = ((op.width - fit_w) // 2, (op.height - fit_h) // 2)
                    canvas.alpha_composite(fg_rgba, dest=offset)
                    return canvas
                finally:
                    if fg_rgba is not resized:
                        fg_rgba.close()
            finally:
                resized.close()
        finally:
            if working is not current:
                working.close()

    if isinstance(op, CropOp):
        if op.x >= cur_w or op.y >= cur_h:
            raise ImageOperationError(
                f"Crop origin ({op.x}, {op.y}) lies outside image dimensions {cur_w}x{cur_h}."
            )
        right = min(cur_w, op.x + op.width)
        bottom = min(cur_h, op.y + op.height)
        return current.crop((op.x, op.y, right, bottom))

    if isinstance(op, RotateOp):
        norm = op.angle % 360.0
        if math.isclose(norm, 0.0, abs_tol=1e-9) or math.isclose(
            norm, 360.0, abs_tol=1e-9
        ):
            return current
        if math.isclose(norm, 90.0, abs_tol=1e-9):
            _check_bounds(
                cur_h, cur_w, max_pixels=max_pixels, max_dimension=max_dimension
            )
            return current.transpose(_pil_image.Transpose.ROTATE_270)
        if math.isclose(norm, 180.0, abs_tol=1e-9):
            return current.transpose(_pil_image.Transpose.ROTATE_180)
        if math.isclose(norm, 270.0, abs_tol=1e-9):
            _check_bounds(
                cur_h, cur_w, max_pixels=max_pixels, max_dimension=max_dimension
            )
            return current.transpose(_pil_image.Transpose.ROTATE_90)

        if op.background == "dominant":
            fill_rgba: RgbaColor = _dominant_rgba(current)
        elif op.background is None:
            fill_rgba = (0, 0, 0, 0)
        else:
            fill_rgba = op.background

        rgba_in = current if current.mode == "RGBA" else current.convert("RGBA")
        try:
            rotated = rgba_in.rotate(
                -op.angle,
                resample=_pil_image.Resampling.BICUBIC,
                expand=True,
                fillcolor=fill_rgba,
            )
            try:
                _check_bounds(
                    rotated.width,
                    rotated.height,
                    max_pixels=max_pixels,
                    max_dimension=max_dimension,
                )
            except BaseException:
                rotated.close()
                raise
            return rotated
        finally:
            if rgba_in is not current:
                rgba_in.close()

    if isinstance(op, BlurOp):
        if op.amount <= 0.0:
            return current
        working = _to_working_mode(current)
        try:
            return working.filter(_pil_filter.GaussianBlur(radius=op.amount * 0.5))
        finally:
            if working is not current:
                working.close()

    if isinstance(op, SharpenOp):
        if op.amount <= 0.0:
            return current
        percent = max(1, round(op.amount * 2.5))
        working = _to_working_mode(current)
        try:
            return working.filter(
                _pil_filter.UnsharpMask(radius=2.0, percent=percent, threshold=3)
            )
        finally:
            if working is not current:
                working.close()

    raise ImageOperationError(f"Unsupported operation {type(op).__name__}.")


def _prepare_mode_for_format(img: PilImage, spec: ImageFormatSpec) -> PilImage:
    """Convert pixel mode cleanly for the target encoder without losing valid alpha."""
    if not spec.supports_alpha:
        if _has_alpha(img):
            rgba = img if img.mode == "RGBA" else img.convert("RGBA")
            white_bg = _pil_image.new("RGBA", rgba.size, (255, 255, 255, 255))
            try:
                white_bg.alpha_composite(rgba)
                return white_bg.convert("RGB")
            finally:
                white_bg.close()
                if rgba is not img:
                    rgba.close()
        if spec.pillow_format == "JPEG" and img.mode in {"RGB", "L", "CMYK"}:
            return img
        if spec.pillow_format == "BMP" and img.mode in {"RGB", "L", "P", "1"}:
            return img
        return img.convert("RGB")

    if spec.pillow_format in {"WEBP", "AVIF"}:
        if img.mode in {"RGB", "RGBA"}:
            return img
        if _has_alpha(img):
            return img.convert("RGBA")
        return img.convert("RGB")

    if spec.pillow_format in {"PNG", "TIFF"}:
        if img.mode in {"1", "L", "LA", "P", "RGB", "RGBA"}:
            return img
        if _has_alpha(img):
            return img.convert("RGBA")
        return img.convert("RGB")

    if spec.pillow_format == "GIF":
        if img.mode in {"P", "L", "RGBA", "RGB"}:
            return img
        return img.convert("RGBA" if _has_alpha(img) else "RGB")

    return img if img.mode in {"RGB", "RGBA"} else img.convert("RGBA")


class PillowImageDriver:
    """ImageDriver implementation backed by Pillow."""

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
    ) -> EncodedImageResult:
        _ensure_pillow_available()
        current, original_format = _open_decoded_image(
            raw_bytes,
            max_pixels=max_pixels,
            max_dimension=max_dimension,
        )

        try:
            for op in operations:
                next_img = _apply_operation(
                    current,
                    op,
                    max_pixels=max_pixels,
                    max_dimension=max_dimension,
                )
                if next_img is not current:
                    current.close()
                    current = next_img

            out_spec = resolve_output_format(target_format, original_format)
            if out_spec.pillow_format == "AVIF" and not _pil_features.check("avif"):
                raise ImageFormatError(
                    "AVIF encoding is not supported by the installed Pillow build (missing libavif)."
                )

            encoded_img = _prepare_mode_for_format(current, out_spec)
            try:
                buf = io.BytesIO()
                save_kwargs: dict[str, Any] = {}
                if out_spec.supports_quality:
                    save_kwargs["quality"] = (
                        quality if quality is not None else default_quality
                    )
                if out_spec.pillow_format in {"JPEG", "PNG"}:
                    save_kwargs["optimize"] = True
                if out_spec.pillow_format == "JPEG" and encoded_img.mode == "CMYK":
                    save_kwargs["subsampling"] = 0

                encoded_img.save(buf, format=out_spec.pillow_format, **save_kwargs)
                return EncodedImageResult(
                    data=buf.getvalue(),
                    width=encoded_img.width,
                    height=encoded_img.height,
                    format_name=out_spec.canonical,
                    mime_type=out_spec.mime_type,
                    extension=out_spec.extension,
                )
            except ImageFormatError:
                raise
            except (OSError, ValueError) as exc:
                raise ImageFormatError(
                    f"Failed to encode image as {out_spec.canonical}: {exc}"
                ) from exc
            finally:
                if encoded_img is not current:
                    encoded_img.close()
        finally:
            current.close()

    def extract_dominant_color(
        self,
        raw_bytes: bytes,
        *,
        max_pixels: int,
    ) -> str:
        _ensure_pillow_available()
        current, _ = _open_decoded_image(raw_bytes, max_pixels=max_pixels)
        try:
            r, g, b, _ = _dominant_rgba(current)
            return f"#{r:02x}{g:02x}{b:02x}"
        finally:
            current.close()


__all__ = ["PillowImageDriver"]
