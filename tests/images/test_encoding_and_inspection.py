from __future__ import annotations

import asyncio
import base64
import io

import PIL.features as pil_features
import pytest
from PIL import Image as PILImage

from swiftpy import Image, ImageFormatError
from swiftpy.images.drivers.base import EncodedImageResult
from swiftpy.images.drivers.pillow import PillowImageDriver
from swiftpy.images.formats import ImageFormatSpec
from swiftpy.images.pipeline import ImageOperation
from tests.images.conftest import get_rgba_pixel, make_jpeg, make_solid_png


async def test_format_conversions_mode_flattening_and_quality_optimize() -> None:
    rgba_png = make_solid_png(64, 48, (40, 180, 90, 128))
    base = Image.from_bytes(rgba_png)

    # Original preserved
    assert await base.mime_type() == "image/png"
    assert await base.extension() == "png"

    # All 7 format methods
    expected_formats = [
        (base.to_webp(), "image/webp", "webp", "WEBP"),
        (base.to_jpg(), "image/jpeg", "jpg", "JPEG"),
        (base.to_jpeg(), "image/jpeg", "jpg", "JPEG"),
        (base.to_png(), "image/png", "png", "PNG"),
        (base.to_gif(), "image/gif", "gif", "GIF"),
        (base.to_avif(), "image/avif", "avif", "AVIF"),
        (base.to_bmp(), "image/bmp", "bmp", "BMP"),
    ]
    for converted, mime, ext, pil_fmt in expected_formats:
        raw = await converted.to_bytes()
        assert await converted.mime_type() == mime
        assert await converted.extension() == ext
        with PILImage.open(io.BytesIO(raw)) as reopened:
            assert reopened.format == pil_fmt
            assert reopened.size == (64, 48)

    # Alpha preservation on PNG, WebP, and GIF (1-bit transparent regions preserved in GIF too)
    clear_corner = PILImage.new("RGBA", (24, 24), (0, 0, 0, 0))
    for y in range(8, 16):
        for x in range(8, 16):
            clear_corner.putpixel((x, y), (40, 180, 90, 255))
    clear_buf = io.BytesIO()
    clear_corner.save(clear_buf, format="PNG")
    clear_corner.close()
    clear_img = Image.from_bytes(clear_buf.getvalue())

    for alpha_img, fmt_name in (
        (clear_img.to_png(), "PNG"),
        (clear_img.to_webp(), "WEBP"),
        (clear_img.to_gif(), "GIF"),
    ):
        with PILImage.open(io.BytesIO(await alpha_img.to_bytes())) as im_a:
            assert im_a.format == fmt_name
            assert get_rgba_pixel(im_a, (0, 0))[3] == 0
            assert get_rgba_pixel(im_a, (12, 12))[3] == 255

    # Alpha flattened onto white when encoding RGBA -> JPEG
    jpg_bytes = await base.to_jpg().to_bytes()
    with PILImage.open(io.BytesIO(jpg_bytes)) as reopened_jpg:
        r, g, b, _ = get_rgba_pixel(reopened_jpg, (10, 10))
        # ~50% green over white -> bright greenish tint, not black
        assert g > r and g > b and r > 120

    # Quality boundaries across JPEG, WebP, and AVIF individually + PNG/GIF safety
    noisy = PILImage.effect_noise((120, 120), 40.0).convert("RGB")
    noisy_buf = io.BytesIO()
    noisy.save(noisy_buf, format="PNG")
    noisy.close()
    noisy_img = Image.from_bytes(noisy_buf.getvalue())

    for creator in (noisy_img.to_jpg, noisy_img.to_webp, noisy_img.to_avif):
        q_neg = await creator().quality(-50).to_bytes()
        q_zero = await creator().quality(0).to_bytes()
        q_one = await creator().quality(1).to_bytes()
        q_max = await creator().quality(100).to_bytes()
        q_over = await creator().quality(150).to_bytes()
        assert q_neg == q_zero == q_one
        assert q_max == q_over
        assert len(q_one) < len(q_max)

    # Lossless/indexed PNG & GIF still succeed cleanly when quality() is specified
    assert len(await noisy_img.to_png().quality(80).to_bytes()) > 0
    assert len(await noisy_img.to_gif().quality(80).to_bytes()) > 0

    with pytest.raises(TypeError, match="int"):
        base.quality(True)

    # Optimize shortcut defaults to webp q=70, or explicit format/quality
    opt_default = base.optimize()
    assert await opt_default.mime_type() == "image/webp"
    assert await opt_default.extension() == "webp"

    opt_jpg = base.optimize(format="jpg", quality=85)
    assert await opt_jpg.mime_type() == "image/jpeg"
    assert await opt_jpg.extension() == "jpg"

    with pytest.raises(ImageFormatError):
        base.optimize(format="psd")

    # Palette (P), grayscale (L), CMYK JPEG, and animated GIF frame-0 handling
    for mode_name, target in (("P", "to_png"), ("L", "to_webp"), ("CMYK", "to_jpg")):
        src = PILImage.new(mode_name, (24, 24), 120)
        src_buf = io.BytesIO()
        src.save(src_buf, format="JPEG" if mode_name == "CMYK" else "PNG")
        src.close()
        target_img = getattr(Image.from_bytes(src_buf.getvalue()), target)()
        assert await target_img.dimensions() == (24, 24)

    f1 = PILImage.new("RGB", (20, 20), (200, 10, 10))
    f2 = PILImage.new("RGB", (20, 20), (10, 200, 10))
    anim_buf = io.BytesIO()
    f1.save(anim_buf, format="GIF", save_all=True, append_images=[f2], duration=50, loop=0)
    f1.close()
    f2.close()
    gif_img = Image.from_bytes(anim_buf.getvalue()).cover(12, 12).to_gif()
    with PILImage.open(io.BytesIO(await gif_img.to_bytes())) as im_gif:
        assert im_gif.size == (12, 12)
        assert getattr(im_gif, "n_frames", 1) == 1

    # Data URI prefix parity across all 6 canonical MIME types
    for fmt_img, expected_mime in (
        (base.to_webp(), "image/webp"),
        (base.to_jpg(), "image/jpeg"),
        (base.to_png(), "image/png"),
        (base.to_gif(), "image/gif"),
        (base.to_avif(), "image/avif"),
        (base.to_bmp(), "image/bmp"),
    ):
        uri = await fmt_img.to_data_uri()
        assert uri.startswith(f"data:{expected_mime};base64,")


async def test_avif_unsupported_raises_clear_format_error(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    def _no_avif(feature: str) -> bool:
        return False

    monkeypatch.setattr(pil_features, "check", _no_avif)
    img = Image.from_bytes(make_solid_png(16, 16)).to_avif()
    with pytest.raises(ImageFormatError, match="AVIF"):
        await img.to_bytes()


async def test_encoder_write_error_raises_image_format_error(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    raw_png = make_solid_png(16, 16)

    def _fail_save(*_args: object, **_kwargs: object) -> None:
        raise OSError("simulated encoder failure")

    monkeypatch.setattr(PILImage.Image, "save", _fail_save)
    img = Image.from_bytes(raw_png).to_webp()
    with pytest.raises(ImageFormatError, match="Failed to encode"):
        await img.to_bytes()


async def test_outputs_str_data_uri_inspection_and_single_encode(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    encode_calls = 0
    orig_process = PillowImageDriver.process

    def _spy_process(
        self: PillowImageDriver,
        raw_bytes: bytes,
        *,
        operations: tuple[ImageOperation, ...],
        target_format: ImageFormatSpec | None,
        quality: int | None,
        default_quality: int,
        max_pixels: int,
        max_dimension: int,
    ) -> EncodedImageResult:
        nonlocal encode_calls
        encode_calls += 1
        return orig_process(
            self,
            raw_bytes,
            operations=operations,
            target_format=target_format,
            quality=quality,
            default_quality=default_quality,
            max_pixels=max_pixels,
            max_dimension=max_dimension,
        )

    monkeypatch.setattr(PillowImageDriver, "process", _spy_process)

    img = (
        Image.from_bytes(make_jpeg(80, 40, (250, 10, 20)))
        .cover(30, 20)
        .to_webp()
        .quality(75)
    )

    # Inside running event loop, unmaterialized str(img) refuses blocking execution
    with pytest.raises(RuntimeError, match="encode"):
        _ = str(img)

    # After async inspection/encode, process() ran ONLY ONCE and str(img) returns cached data URI
    assert await img.width() == 30
    assert await img.height() == 20
    assert await img.dimensions() == (30, 20)
    assert await img.mime_type() == "image/webp"
    assert await img.extension() == "webp"
    b64 = await img.to_base64()
    raw = await img.to_bytes()
    uri = await img.to_data_uri()
    assert await img.encode() is img
    assert str(img) == uri
    assert uri == f"data:image/webp;base64,{b64}"
    assert base64.b64decode(b64) == raw
    assert encode_calls == 1


def test_sync_str_data_uri_outside_event_loop() -> None:
    img = Image.from_bytes(make_solid_png(12, 12, (10, 20, 30, 255))).to_png()
    uri = str(img)
    assert uri.startswith("data:image/png;base64,")
    assert awaitable_roundtrip(uri) == (12, 12)


def awaitable_roundtrip(data_uri: str) -> tuple[int, int]:
    _, b64 = data_uri.split(",", 1)
    with PILImage.open(io.BytesIO(base64.b64decode(b64))) as im:
        return im.size


async def test_dominant_color_ignores_transparency_and_handles_all_transparent(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    # 80% transparent canvas with 20% solid vivid blue center
    im = PILImage.new("RGBA", (50, 50), (0, 0, 0, 0))
    for y in range(20, 30):
        for x in range(20, 30):
            im.putpixel((x, y), (20, 90, 240, 255))
    buf = io.BytesIO()
    im.save(buf, format="PNG")
    im.close()

    # Concurrent dominant_color() calls on one Image serialize and compute exactly once
    dom_calls = 0
    orig_extract = PillowImageDriver.extract_dominant_color

    def _spy_extract(
        self: PillowImageDriver, raw_bytes: bytes, *, max_pixels: int
    ) -> str:
        nonlocal dom_calls
        dom_calls += 1
        return orig_extract(self, raw_bytes, max_pixels=max_pixels)

    monkeypatch.setattr(PillowImageDriver, "extract_dominant_color", _spy_extract)
    dom_img = Image.from_bytes(buf.getvalue())
    results = await asyncio.gather(*(dom_img.dominant_color() for _ in range(8)))
    assert all(color == "#145af0" for color in results)
    assert dom_calls == 1

    # Fully transparent fallback -> #000000
    all_clear = make_solid_png(16, 16, (255, 0, 0, 0))
    assert await Image.from_bytes(all_clear).dominant_color() == "#000000"

    # Partial transparency threshold (< 128 ignored, >= 128 counted) & multi-color majority
    partial = PILImage.new("RGBA", (40, 40), (250, 10, 10, 100))
    for y in range(20, 40):
        for x in range(40):
            partial.putpixel((x, y), (30, 190, 40, 200) if x < 30 else (10, 20, 220, 240))
    p_buf = io.BytesIO()
    partial.save(p_buf, format="PNG")
    partial.close()
    dom_multi = await Image.from_bytes(p_buf.getvalue()).dominant_color()
    # Green block (75% of opaque >= 128 area) wins over red low-alpha background & smaller blue block
    g_val = int(dom_multi[3:5], 16)
    r_val = int(dom_multi[1:3], 16)
    b_val = int(dom_multi[5:7], 16)
    assert g_val > r_val and g_val > b_val
