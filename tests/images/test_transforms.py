from __future__ import annotations

import io
from pathlib import Path

import pytest
from PIL import Image as PILImage

from swiftpy import (
    Image,
    ImageOperationError,
    Request,
    TestClient,
    json_response,
)
from tests.images.conftest import (
    build_multipart_body,
    create_storage_app,
    get_rgba_pixel,
    make_exif_jpeg_with_gps,
    make_quadrant_png,
    make_solid_png,
)


async def test_immutability_and_pipeline_ordering() -> None:
    quad = make_quadrant_png(40, 40)
    base = Image.from_bytes(quad)

    cropped_first = base.crop(20, 20, x=20, y=0).resize(10, 10)  # Top-right Green -> 10x10
    resized_first = base.resize(20, 20).crop(10, 10, x=0, y=0)  # Top-left Red -> 10x10

    assert await base.dimensions() == (40, 40)
    assert await cropped_first.dimensions() == (10, 10)
    assert await resized_first.dimensions() == (10, 10)

    with PILImage.open(io.BytesIO(await cropped_first.to_bytes())) as im_green:
        px_g = get_rgba_pixel(im_green, (5, 5))
        assert px_g[1] > 200 and px_g[0] < 30

    with PILImage.open(io.BytesIO(await resized_first.to_bytes())) as im_red:
        px_r = get_rgba_pixel(im_red, (5, 5))
        assert px_r[0] > 200 and px_r[1] < 30


async def test_resize_and_scale_semantics() -> None:
    img = Image.from_bytes(make_solid_png(100, 50))

    assert await img.resize(80, 60).dimensions() == (80, 60)
    assert await img.resize(width=200).dimensions() == (200, 100)
    assert await img.resize(height=100).dimensions() == (200, 100)

    # scale() downscales proportionally but NEVER upscales
    assert await img.scale(80, 60).dimensions() == (80, 40)
    assert await img.scale(width=50).dimensions() == (50, 25)
    assert await img.scale(height=25).dimensions() == (50, 25)
    assert await img.scale(400, 400).dimensions() == (100, 50)
    assert await img.scale(width=400).dimensions() == (100, 50)

    with pytest.raises(ValueError, match="at least one"):
        img.resize()
    with pytest.raises(ValueError, match="at least one"):
        img.scale()
    with pytest.raises(TypeError, match="int"):
        img.resize(True, 10)
    with pytest.raises(ValueError, match="at least 1"):
        img.resize(0, 10)


async def test_cover_contain_backgrounds_and_crop() -> None:
    wide = Image.from_bytes(make_solid_png(100, 40, (20, 140, 200, 255)))

    covered = wide.cover(40, 40)
    assert await covered.dimensions() == (40, 40)

    # Contain with transparent default
    contained_trans = wide.contain(100, 100)
    assert await contained_trans.dimensions() == (100, 100)
    with PILImage.open(io.BytesIO(await contained_trans.to_bytes())) as im_t:
        assert get_rgba_pixel(im_t, (0, 0))[3] == 0
        assert get_rgba_pixel(im_t, (50, 50))[:3] == (20, 140, 200)

    # Contain with hex background
    contained_hex = wide.contain(100, 100, "#ffffff")
    with PILImage.open(io.BytesIO(await contained_hex.to_bytes())) as im_h:
        assert get_rgba_pixel(im_h, (0, 0)) == (255, 255, 255, 255)

    # Contain with dominant background
    contained_dom = wide.contain(100, 100, "dominant")
    with PILImage.open(io.BytesIO(await contained_dom.to_bytes())) as im_d:
        assert get_rgba_pixel(im_d, (0, 0)) == (20, 140, 200, 255)

    # Invalid background rejected eagerly
    with pytest.raises(ValueError, match="background color"):
        wide.contain(100, 100, "not-a-color")

    # Crop origin, offset, edge clip, and out-of-bounds
    quad = Image.from_bytes(make_quadrant_png(40, 40))
    assert await quad.crop(30, 20).dimensions() == (30, 20)
    cropped_bl = quad.crop(15, 15, x=2, y=25)
    assert await cropped_bl.dimensions() == (15, 15)
    with PILImage.open(io.BytesIO(await cropped_bl.to_bytes())) as im_bl:
        assert get_rgba_pixel(im_bl, (5, 5)) == (0, 0, 255, 255)

    # Edge clipping when width extends past right boundary
    assert await quad.crop(30, 20, x=25, y=30).dimensions() == (15, 10)

    # Out-of-bounds origin raises ImageOperationError
    with pytest.raises(ImageOperationError, match="outside image dimensions"):
        await quad.crop(10, 10, x=40, y=0).to_bytes()

    with pytest.raises(ValueError, match="non-negative"):
        quad.crop(10, 10, x=-1)


async def test_orient_clockwise_rotate_blur_sharpen_grayscale_and_flips() -> None:
    # 1. EXIF orient (40x20 with Orientation=6 -> 90 deg CW -> 20x40, red on right)
    exif_jpg = make_exif_jpeg_with_gps(orientation=6)
    oriented = Image.from_bytes(exif_jpg).orient()
    assert await oriented.dimensions() == (20, 40)
    with PILImage.open(io.BytesIO(await oriented.to_bytes())) as im_or:
        right_px = get_rgba_pixel(im_or, (15, 10))
        left_px = get_rgba_pixel(im_or, (4, 10))
        assert right_px[0] > 200 and left_px[2] > 200

    # 2. Clockwise rotate(90): top-left Red moves to top-right
    quad = Image.from_bytes(make_quadrant_png(40, 40))
    rot90 = quad.rotate(90)
    assert await rot90.dimensions() == (40, 40)
    with PILImage.open(io.BytesIO(await rot90.to_bytes())) as im_r90:
        assert get_rgba_pixel(im_r90, (30, 10)) == (255, 0, 0, 255)  # top-right = Red
        assert get_rgba_pixel(im_r90, (10, 10)) == (0, 0, 255, 255)  # top-left = Blue

    # Arbitrary rotate(45) with background fill expands canvas and fills corners
    rot45 = quad.rotate(45, "#ffffff")
    w45, h45 = await rot45.dimensions()
    assert w45 > 40 and h45 > 40
    with PILImage.open(io.BytesIO(await rot45.to_bytes())) as im_r45:
        assert get_rgba_pixel(im_r45, (0, 0)) == (255, 255, 255, 255)

    # Rotation boundary angles (0, 360, -360, 720, 180, -180, 270, -90, 450, -45)
    for noop_angle in (0, 360, -360, 720):
        rot_noop = quad.rotate(noop_angle)
        assert await rot_noop.dimensions() == (40, 40)
        with PILImage.open(io.BytesIO(await rot_noop.to_bytes())) as im_noop:
            assert get_rgba_pixel(im_noop, (10, 10)) == (255, 0, 0, 255)

    for half_turn in (180, -180):
        with PILImage.open(io.BytesIO(await quad.rotate(half_turn).to_bytes())) as im_180:
            assert get_rgba_pixel(im_180, (10, 10)) == (255, 255, 0, 255)  # Yellow TL
            assert get_rgba_pixel(im_180, (30, 30)) == (255, 0, 0, 255)  # Red BR

    for angle_270 in (270, -90):
        with PILImage.open(io.BytesIO(await quad.rotate(angle_270).to_bytes())) as im_270:
            assert get_rgba_pixel(im_270, (10, 10)) == (0, 255, 0, 255)  # Green TL
            assert get_rgba_pixel(im_270, (10, 30)) == (255, 0, 0, 255)  # Red BL

    with PILImage.open(io.BytesIO(await quad.rotate(450).to_bytes())) as im_450:
        assert get_rgba_pixel(im_450, (30, 10)) == (255, 0, 0, 255)  # 450 % 360 == 90 CW

    # Negative non-right angle rotates counter-clockwise and supports transparent or hex corners
    rot_neg45_trans = quad.rotate(-45)
    assert await rot_neg45_trans.dimensions() == (w45, h45)
    with PILImage.open(io.BytesIO(await rot_neg45_trans.to_png().to_bytes())) as im_neg45:
        assert get_rgba_pixel(im_neg45, (0, 0))[3] == 0
    with PILImage.open(io.BytesIO(await rot_neg45_trans.to_jpg().to_bytes())) as im_neg45_jpg:
        assert min(get_rgba_pixel(im_neg45_jpg, (0, 0))[:3]) >= 250

    for bad_angle in (float("nan"), float("inf"), float("-inf")):
        with pytest.raises(ValueError, match="finite"):
            quad.rotate(bad_angle)
    with pytest.raises(TypeError, match="number"):
        quad.rotate(True)
    with pytest.raises(ValueError, match="background color"):
        quad.rotate(45, "invalid-bg")

    # Rotate with dominant fill
    solid_dom = Image.from_bytes(make_solid_png(30, 30, (12, 34, 56, 255))).rotate(30, "dominant")
    with PILImage.open(io.BytesIO(await solid_dom.to_bytes())) as im_dom:
        assert get_rgba_pixel(im_dom, (0, 0)) == (12, 34, 56, 255)

    # 3. Flip vertically & horizontally
    with PILImage.open(io.BytesIO(await quad.flip_vertically().to_bytes())) as im_fv:
        assert get_rgba_pixel(im_fv, (5, 5)) == (0, 0, 255, 255)  # Blue moved top-left
    with PILImage.open(io.BytesIO(await quad.flip_horizontally().to_bytes())) as im_fh:
        assert get_rgba_pixel(im_fh, (5, 5)) == (0, 255, 0, 255)  # Green moved top-left

    # 4. Grayscale preserves alpha on RGBA PNG
    semi_trans = Image.from_bytes(make_solid_png(20, 20, (255, 0, 0, 128))).grayscale()
    with PILImage.open(io.BytesIO(await semi_trans.to_bytes())) as im_gs:
        r, g, b, a = get_rgba_pixel(im_gs, (10, 10))
        assert r == g == b
        assert a == 128

    # 5. Blur and sharpen (0..100 validation, max 100, and measurable edge contrast gain)
    blurred_op = quad.blur(2)
    blurred_bytes = await blurred_op.to_bytes()
    with PILImage.open(io.BytesIO(blurred_bytes)) as im_blur_edge:
        # Transition across vertical seam x=19..21 at y=10 was softened by blur(2)
        seam_l_b = get_rgba_pixel(im_blur_edge, (19, 10))
        seam_r_b = get_rgba_pixel(im_blur_edge, (21, 10))
        blur_contrast = abs(seam_l_b[0] - seam_r_b[0])

    sharpened_bytes = await blurred_op.sharpen(10).to_bytes()
    with PILImage.open(io.BytesIO(sharpened_bytes)) as im_sharp_edge:
        seam_l_s = get_rgba_pixel(im_sharp_edge, (19, 10))
        seam_r_s = get_rgba_pixel(im_sharp_edge, (21, 10))
        sharp_contrast = abs(seam_l_s[0] - seam_r_s[0])

    assert sharp_contrast > blur_contrast

    with PILImage.open(io.BytesIO(await quad.blur(5).to_bytes())) as im_blur:
        seam = get_rgba_pixel(im_blur, (19, 10))
        assert seam[0] > 40 and seam[1] > 40

    assert await quad.blur(100).dimensions() == (40, 40)
    assert await quad.sharpen(100).dimensions() == (40, 40)
    assert await quad.blur(0).dimensions() == (40, 40)
    assert await quad.sharpen(0).dimensions() == (40, 40)

    for bad in (-1, 101, float("nan")):
        with pytest.raises(ValueError):
            quad.blur(bad)
        with pytest.raises(ValueError):
            quad.sharpen(bad)


async def test_when_unless_conditionable_and_request_boolean(tmp_path: Path) -> None:
    app = create_storage_app(tmp_path)

    @app.post("/transform")
    async def transform_route(request: Request) -> object:
        # Calling request.boolean() BEFORE await request.image() works on multipart POST
        crop_before_image = request.boolean("crop")
        img = await request.image("avatar")
        assert img is not None
        processed = (
            img.when(crop_before_image, lambda i: i.cover(24, 24))
            .unless(
                request.boolean("preserve_format"),
                lambda i: i.to_webp(),
            )
            .when(
                request.boolean("scale_width", default=False),
                lambda i, cond: i.resize(width=10) if cond else i,
            )
        )
        return json_response(
            {
                "dims": await processed.dimensions(),
                "mime": await processed.mime_type(),
                "crop_flag": crop_before_image,
                "preserve_flag": request.boolean("preserve_format"),
                "missing_true_default": request.boolean("missing_key", default=True),
            }
        )

    client = TestClient(app)

    headers, body = build_multipart_body(
        files={"avatar": ("pic.png", "image/png", make_solid_png(60, 40))},
        fields={"crop": "true", "preserve_format": "0"},
    )
    res = await client.post("/transform", data=body, headers=headers)
    assert res.status_code == 200
    assert res.json() == {
        "dims": [24, 24],
        "mime": "image/webp",
        "crop_flag": True,
        "preserve_flag": False,
        "missing_true_default": True,
    }

    # Preserve format & skip crop
    headers2, body2 = build_multipart_body(
        files={"avatar": ("pic.png", "image/png", make_solid_png(60, 40))},
        fields={"crop": "off", "preserve_format": "yes"},
    )
    res2 = await client.post("/transform", data=body2, headers=headers2)
    assert res2.status_code == 200
    assert res2.json()["dims"] == [60, 40]
    assert res2.json()["mime"] == "image/png"

    # Request.boolean() also works on JSON & GET query strings
    @app.post("/json-bool")
    async def json_bool(request: Request) -> dict[str, bool]:
        return {
            "a": request.boolean("a"),
            "b": request.boolean("b"),
            "c": request.boolean("c"),
            "d": request.boolean("d"),
            "missing": request.boolean("missing", default=True),
        }

    res_j = await client.post(
        "/json-bool?d=on",
        json={"a": True, "b": 0, "c": "1"},
    )
    assert res_j.json() == {
        "a": True,
        "b": False,
        "c": True,
        "d": True,
        "missing": True,
    }

    # Request.boolean() treats NaN as default (False), not True
    req_nan = Request(
        {"type": "http", "method": "POST", "path": "/", "query_string": b"q=1", "headers": []},
        None,
    )
    req_nan._input_cache = {"nan_val": float("nan"), "inf_val": float("inf")}
    req_nan._input_loaded = True
    assert req_nan.boolean("nan_val", default=False) is False
    assert req_nan.boolean("inf_val", default=False) is False

    # Awaitable callback rejected cleanly, default branch, unless() 2-arg original value & callable conditions work
    img = Image.from_bytes(make_solid_png(10, 10))

    unless_falsy_received: list[str] = []
    empty_fmt = ""

    def _unless_falsy_cb(i: Image, val: str) -> Image:
        unless_falsy_received.append(val)
        return i.resize(width=8)

    assert await img.unless(empty_fmt, _unless_falsy_cb).width() == 8
    assert unless_falsy_received == [""]

    unless_truthy_default_received: list[str] = []
    explicit_fmt = "png"

    def _unless_default_cb(i: Image, val: str) -> Image:
        unless_truthy_default_received.append(val)
        return i.resize(width=6)

    assert (
        await img.unless(
            explicit_fmt,
            lambda i: i.resize(width=4),
            default=_unless_default_cb,
        ).width()
        == 6
    )
    assert unless_truthy_default_received == ["png"]

    # Callable condition predicates in when() and unless()
    assert await img.when(lambda i: i.file() is None, lambda i: i.resize(width=7)).width() == 7
    assert await img.unless(lambda i: i.file() is not None, lambda i: i.resize(width=5)).width() == 5

    default_applied = img.when(
        False,
        lambda i: i.resize(width=4),
        default=lambda i: i.resize(width=6),
    )
    assert await default_applied.width() == 6
    assert await img.width() == 10

    def _return_none(_i: Image) -> None:
        return None

    assert await img.when(True, _return_none).dimensions() == (10, 10)

    def _raise_cb(_i: Image) -> Image:
        raise RuntimeError("boom inside callback")

    with pytest.raises(RuntimeError, match="boom inside callback"):
        img.when(True, _raise_cb)

    def _return_invalid(_i: Image) -> Image:
        return "not-an-image"  # type: ignore[return-value]

    with pytest.raises(TypeError, match="Image or None"):
        img.when(True, _return_invalid)

    async def _async_cb(i: Image) -> Image:
        return i

    with pytest.raises(TypeError, match="synchronous"):
        img.when(True, _async_cb)  # type: ignore[arg-type]
