from __future__ import annotations

import io
import struct
import zlib
from collections.abc import Iterator
from pathlib import Path
from typing import Any

import pytest
from PIL import Image as PILImage

from swiftpy import Application, FilesystemManager, HttpFake, ImageManager
from swiftpy.core.container import set_container


@pytest.fixture(autouse=True)
def _reset_image_globals() -> Iterator[None]:
    """Reset standalone ImageManager, FilesystemManager, and HttpFake before/after each test."""
    ImageManager.set_instance(None)
    FilesystemManager._instance = None
    HttpFake.clear()
    yield
    HttpFake.clear()
    FilesystemManager._instance = None
    ImageManager.set_instance(None)


def make_solid_png(
    width: int = 40,
    height: int = 30,
    color: tuple[int, int, int, int] = (220, 40, 60, 255),
) -> bytes:
    """Create an in-memory PNG image filled with ``color``."""
    buf = io.BytesIO()
    im = PILImage.new("RGBA", (width, height), color)
    try:
        im.save(buf, format="PNG")
        return buf.getvalue()
    finally:
        im.close()


def make_quadrant_png(width: int = 40, height: int = 40) -> bytes:
    """
    Create a 4-quadrant marker PNG:
    top-left=Red, top-right=Green, bottom-left=Blue, bottom-right=Yellow.
    """
    buf = io.BytesIO()
    im = PILImage.new("RGBA", (width, height), (0, 0, 0, 255))
    half_w = width // 2
    half_h = height // 2
    try:
        for y in range(height):
            for x in range(width):
                if y < half_h and x < half_w:
                    im.putpixel((x, y), (255, 0, 0, 255))
                elif y < half_h:
                    im.putpixel((x, y), (0, 255, 0, 255))
                elif x < half_w:
                    im.putpixel((x, y), (0, 0, 255, 255))
                else:
                    im.putpixel((x, y), (255, 255, 0, 255))
        im.save(buf, format="PNG")
        return buf.getvalue()
    finally:
        im.close()


def make_jpeg(
    width: int = 80,
    height: int = 60,
    color: tuple[int, int, int] = (30, 120, 220),
) -> bytes:
    """Create an in-memory JPEG image."""
    buf = io.BytesIO()
    im = PILImage.new("RGB", (width, height), color)
    try:
        im.save(buf, format="JPEG", quality=92)
        return buf.getvalue()
    finally:
        im.close()


def make_exif_jpeg_with_gps(orientation: int = 6) -> bytes:
    """
    Create a 40x20 asymmetric JPEG (top half red, bottom half blue) tagged with EXIF
    Orientation and a synthetic GPS IFD to verify EXIF orient() and GPS stripping.
    """
    im = PILImage.new("RGB", (40, 20), (0, 0, 255))
    for y in range(10):
        for x in range(40):
            im.putpixel((x, y), (255, 0, 0))
    exif = im.getexif()
    exif[274] = orientation  # EXIF Orientation tag
    gps_ifd = exif.get_ifd(0x8825)
    gps_ifd[1] = "N"
    gps_ifd[2] = (37.0, 46.0, 0.0)
    gps_ifd[3] = "W"
    buf = io.BytesIO()
    try:
        im.save(buf, format="JPEG", quality=95, exif=exif.tobytes())
        return buf.getvalue()
    finally:
        im.close()


def make_png_bomb_header(width: int = 30_000, height: int = 30_000) -> bytes:
    """Construct a tiny synthetic PNG whose IHDR header advertises massive dimensions."""
    ihdr_data = struct.pack(">IIBBBBB", width, height, 8, 2, 0, 0, 0)
    ihdr_crc = zlib.crc32(b"IHDR" + ihdr_data) & 0xFFFFFFFF
    ihdr_chunk = struct.pack(">I", 13) + b"IHDR" + ihdr_data + struct.pack(">I", ihdr_crc)
    iend_crc = zlib.crc32(b"IEND") & 0xFFFFFFFF
    iend_chunk = struct.pack(">I", 0) + b"IEND" + struct.pack(">I", iend_crc)
    return b"\x89PNG\r\n\x1a\n" + ihdr_chunk + iend_chunk


def build_multipart_body(
    *,
    files: dict[str, tuple[str, str, bytes]] | None = None,
    fields: dict[str, str] | None = None,
    boundary: str = "----SwiftPYImgBoundary123",
) -> tuple[dict[str, str], bytes]:
    """Build a raw ASGI multipart/form-data request payload and Content-Type header."""
    chunks: list[bytes] = []
    for name, value in (fields or {}).items():
        chunks.append(
            (
                f"--{boundary}\r\n"
                f'Content-Disposition: form-data; name="{name}"\r\n\r\n'
                f"{value}\r\n"
            ).encode()
        )
    for name, (filename, content_type, data) in (files or {}).items():
        chunks.append(
            (
                f"--{boundary}\r\n"
                f'Content-Disposition: form-data; name="{name}"; filename="{filename}"\r\n'
                f"Content-Type: {content_type}\r\n\r\n"
            ).encode()
            + data
            + b"\r\n"
        )
    chunks.append(f"--{boundary}--\r\n".encode())
    body = b"".join(chunks)
    headers = {"content-type": f"multipart/form-data; boundary={boundary}"}
    return headers, body


def get_rgba_pixel(
    im: PILImage.Image, xy: tuple[int, int]
) -> tuple[int, int, int, int]:
    """Read an RGBA pixel tuple from a Pillow image cleanly for strict typing."""
    rgba = im if im.mode == "RGBA" else im.convert("RGBA")
    try:
        px = rgba.getpixel(xy)
        assert isinstance(px, tuple) and len(px) == 4
        return (px[0], px[1], px[2], px[3])
    finally:
        if rgba is not im:
            rgba.close()


def create_storage_app(
    tmp_path: Path,
    *,
    images_cfg: dict[str, Any] | None = None,
    extra_disks: dict[str, dict[str, Any]] | None = None,
) -> Application:
    """Create an isolated Application configured with temporary local/public disks."""
    private_root = tmp_path / "storage" / "private"
    public_root = tmp_path / "storage" / "public"
    private_root.mkdir(parents=True, exist_ok=True)
    public_root.mkdir(parents=True, exist_ok=True)

    disks: dict[str, dict[str, Any]] = {
        "local": {
            "driver": "local",
            "root": str(private_root),
            "visibility": "private",
        },
        "public": {
            "driver": "local",
            "root": str(public_root),
            "url": "/storage",
            "visibility": "public",
        },
    }
    if extra_disks:
        disks.update(extra_disks)

    cfg: dict[str, Any] = {
        "filesystems": {
            "default": "local",
            "disks": disks,
        },
    }
    if images_cfg is not None:
        cfg["images"] = images_cfg

    app = Application(
        config=cfg,
        auto_discover_providers=False,
        project_root=tmp_path,
    )
    app.container.instance(FilesystemManager, FilesystemManager(app.config))
    set_container(app.container)
    return app
