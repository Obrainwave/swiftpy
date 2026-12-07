from __future__ import annotations

from pathlib import Path
from typing import Literal, assert_type

import pytest

from swiftpy import (
    EncodedImageResult,
    Image,
    ImageDecodeError,
    ImageDependencyError,
    ImageDriver,
    ImageException,
    ImageFormatError,
    ImageManager,
    ImageOperationError,
    ImageSecurityError,
    ImageSourceError,
    PillowImageDriver,
    Request,
    Storage,
    UploadedFile,
)
from swiftpy import image as image_validation_rule
from swiftpy.validation.rules.file import ImageRule
from tests.images.conftest import make_solid_png


async def _verify_v048_images_static_types(request: Request, tmp_path: Path) -> None:
    """Static type-checker contract for v0.4.8 fluent image manipulation APIs."""
    # Ensure existing validation helper `image()` is preserved without shadowing
    _rule = assert_type(image_validation_rule(), ImageRule)

    # Factories
    img_b = assert_type(Image.from_bytes(b"abc"), Image)
    img_b64 = assert_type(Image.from_base64("YWJj"), Image)
    img_p = assert_type(Image.from_path(tmp_path / "a.png"), Image)
    img_u = assert_type(Image.from_url("https://example.com/a.png"), Image)
    img_s = assert_type(Image.from_storage("avatars/a.png", disk="public"), Image)
    img_d = assert_type(Storage.disk("public").image("avatars/a.png"), Image)
    img_def = assert_type(Storage.image("avatars/a.png"), Image)
    img_req = assert_type(await request.image("avatar"), Image | None)
    flag = assert_type(request.boolean("crop"), bool)

    if img_req is not None:
        _up = assert_type(img_req.file(), UploadedFile | None)
        _ = _up

    # Fluent immutable transforms & encoding
    chained = assert_type(
        img_b.resize(800, 600)
        .resize(width=800)
        .resize(height=600)
        .scale(800, 600)
        .scale(width=400)
        .scale(height=300)
        .cover(400, 400)
        .contain(400, 400, "dominant")
        .crop(300, 200, x=10, y=5)
        .orient()
        .rotate(90, "#ffffff")
        .blur(5)
        .grayscale()
        .sharpen(10)
        .flip_vertically()
        .flip_horizontally()
        .when(flag, lambda i: i.cover(200, 200))
        .when(lambda i: i.file() is not None, lambda i: i.resize(width=180))
        .unless(flag, lambda i: i.to_webp())
        .unless(lambda i: i.file() is None, lambda i: i.grayscale())
        .unless(
            "webp" if flag else None,
            lambda i, fmt: i.to_webp() if fmt is None else i,
        )
        .when(
            "webp" if flag else None,
            lambda i: i.cover(150, 150),
            default=lambda i, fmt: i.to_png() if fmt is None else i,
        )
        .to_jpg()
        .to_jpeg()
        .to_png()
        .to_gif()
        .to_avif()
        .to_bmp()
        .to_webp()
        .quality(80)
        .optimize(format="webp", quality=70),
        Image,
    )

    # Async outputs & inspection
    _enc = assert_type(await chained.encode(), Image)
    _raw = assert_type(await chained.to_bytes(), bytes)
    _out_b64 = assert_type(await chained.to_base64(), str)
    _uri = assert_type(await chained.to_data_uri(), str)
    _mime = assert_type(await chained.mime_type(), str)
    _ext = assert_type(await chained.extension(), str)
    _dims = assert_type(await chained.dimensions(), tuple[int, int])
    _w = assert_type(await chained.width(), int)
    _h = assert_type(await chained.height(), int)
    _dom = assert_type(await chained.dominant_color(), str)

    # Storage methods
    _p1 = assert_type(await chained.store("avatars"), str | Literal[False])
    _p2 = assert_type(
        await chained.store_as("avatars", "a.webp", disk="public"),
        str | Literal[False],
    )
    _p3 = assert_type(
        await chained.store_publicly("avatars", "public"), str | Literal[False]
    )
    _p4 = assert_type(
        await chained.store_publicly_as("avatars", "a.webp", "public"),
        str | Literal[False],
    )

    _drv: ImageDriver = PillowImageDriver()
    _mgr = assert_type(ImageManager.get_instance(), ImageManager)
    _ = (
        _rule,
        img_b64,
        img_p,
        img_u,
        img_s,
        img_d,
        img_def,
        _enc,
        _raw,
        _out_b64,
        _uri,
        _mime,
        _ext,
        _dims,
        _w,
        _h,
        _dom,
        _p1,
        _p2,
        _p3,
        _p4,
        _drv,
        _mgr,
        EncodedImageResult,
        ImageDecodeError,
        ImageDependencyError,
        ImageException,
        ImageFormatError,
        ImageOperationError,
        ImageSecurityError,
        ImageSourceError,
    )


@pytest.mark.asyncio
async def test_v048_images_typing_runtime_smoke(tmp_path: Path) -> None:
    img = Image.from_bytes(make_solid_png(20, 20)).cover(10, 10).to_webp()
    assert await img.dimensions() == (10, 10)
    assert await img.mime_type() == "image/webp"
    _ = _verify_v048_images_static_types
    _ = tmp_path
