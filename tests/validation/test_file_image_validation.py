from __future__ import annotations

import asyncio
import contextlib
import io
import json
import struct
import tempfile
import zipfile
import zlib
from collections.abc import AsyncGenerator
from contextlib import asynccontextmanager
from pathlib import Path
from typing import Any

import pytest

import swiftpy.filesystem.uploads.handlers as upload_handlers
from swiftpy import (
    Application,
    BaseSchema,
    FormRequest,
    Request,
    Response,
    SometimesRule,
    UploadedFile,
    extensions,
    file,
    image,
    json_response,
    max_,
    mimes,
    mimetypes,
    min_,
    nullable,
    required,
    sometimes,
    validate,
)
from swiftpy.core.config import Config, ConfigurationError
from swiftpy.filesystem.exceptions import PathTraversalError
from swiftpy.filesystem.manager import FilesystemManager
from swiftpy.testing.http_client import TestClient
from swiftpy.validation.rules.builtin import BetweenRule, MaxRule, MinRule
from swiftpy.validation.rules.registry import RuleRegistry


def _png_chunk(tag: bytes, payload: bytes) -> bytes:
    crc = zlib.crc32(tag + payload) & 0xFFFFFFFF
    return struct.pack(">I", len(payload)) + tag + payload + struct.pack(">I", crc)


def _make_valid_png(width: int = 1, height: int = 1) -> bytes:
    ihdr = struct.pack(">IIBBBBB", width, height, 8, 6, 0, 0, 0)
    raw_scanline = b"\x00" + b"\xff\x00\x00\xff" * width
    idat = zlib.compress(raw_scanline * height)
    return (
        b"\x89PNG\r\n\x1a\n"
        + _png_chunk(b"IHDR", ihdr)
        + _png_chunk(b"IDAT", idat)
        + _png_chunk(b"IEND", b"")
    )


def _make_valid_webp() -> bytes:
    vp8_payload = b"\x30\x01\x00\x9d\x01\x2a\x01\x00\x01\x00\x02\x00\x34\x25"
    vp8_chunk = b"VP8 " + struct.pack("<I", len(vp8_payload)) + vp8_payload
    return b"RIFF" + struct.pack("<I", 4 + len(vp8_chunk)) + b"WEBP" + vp8_chunk


def _make_valid_bmp() -> bytes:
    pixel_data = b"\x00\x00\xff\x00"  # 1x1 BGR + 1 padding byte
    file_size = 14 + 40 + len(pixel_data)
    file_header = b"BM" + struct.pack("<IHHI", file_size, 0, 0, 54)
    dib_header = struct.pack("<IIIHHIIIIII", 40, 1, 1, 1, 24, 0, len(pixel_data), 2835, 2835, 0, 0)
    return file_header + dib_header + pixel_data


def _make_valid_ico(png_bytes: bytes) -> bytes:
    icondir = struct.pack("<HHH", 0, 1, 1)
    entry = struct.pack("<BBBBHHII", 1, 1, 0, 0, 1, 32, len(png_bytes), 22)
    return icondir + entry + png_bytes


def _make_valid_tiff() -> bytes:
    # Little-endian TIFF with 2 IFD entries (ImageWidth=1, ImageLength=1)
    header = b"II*\x00" + struct.pack("<I", 8)
    ifd_count = struct.pack("<H", 2)
    tag_w = struct.pack("<HHII", 256, 4, 1, 1)
    tag_h = struct.pack("<HHII", 257, 4, 1, 1)
    next_ifd = struct.pack("<I", 0)
    return header + ifd_count + tag_w + tag_h + next_ifd


PNG_1X1_BYTES = _make_valid_png()
JPEG_1X1_BYTES = (
    b"\xff\xd8\xff\xe0\x00\x10JFIF\x00\x01\x01\x00\x00\x01\x00\x01\x00\x00"
    b"\xff\xdb\x00C\x00" + (b"\x01" * 64)
    + b"\xff\xc0\x00\x0b\x08\x00\x01\x00\x01\x01\x01\x11\x00"
    b"\xff\xc4\x00\x1f\x00\x00\x01\x05\x01\x01\x01\x01\x01\x01\x00\x00\x00\x00\x00\x00\x00"
    b"\x00\x01\x02\x03\x04\x05\x06\x07\x08\x09\x0a\x0b"
    b"\xff\xda\x00\x08\x01\x01\x00\x00?\x00\x7f\xff\xd9"
)
GIF89A_BYTES = (
    b"GIF89a\x01\x00\x01\x00\x80\x00\x00"
    b"\xff\xff\xff\x00\x00\x00"
    b"!\xf9\x04\x01\x00\x00\x00\x00"
    b",\x00\x00\x00\x00\x01\x00\x01\x00\x00"
    b"\x02\x02D\x01\x00;"
)
GIF87A_BYTES = (
    b"GIF87a\x01\x00\x01\x00\x80\x00\x00"
    b"\xff\xff\xff\x00\x00\x00"
    b",\x00\x00\x00\x00\x01\x00\x01\x00\x00"
    b"\x02\x02D\x01\x00;"
)
WEBP_1X1_BYTES = _make_valid_webp()
BMP_1X1_BYTES = _make_valid_bmp()
ICO_1X1_BYTES = _make_valid_ico(PNG_1X1_BYTES)
TIFF_1X1_BYTES = _make_valid_tiff()
AVIF_BYTES = b"\x00\x00\x00\x1cftypavif\x00\x00\x00\x00avifmif1miaf"
HEIC_BYTES = b"\x00\x00\x00\x18ftypmif1\x00\x00\x00\x00mif1heic"
SVG_BYTES = b'<?xml version="1.0" encoding="UTF-8"?><svg xmlns="http://www.w3.org/2000/svg" width="10" height="10"></svg>'
def _make_valid_ooxml(entry_path: str) -> bytes:
    buf = io.BytesIO()
    with zipfile.ZipFile(buf, mode="w", compression=zipfile.ZIP_STORED) as zf:
        zf.writestr("[Content_Types].xml", '<?xml version="1.0"?><Types/>')
        zf.writestr(entry_path, "<xml/>")
    return buf.getvalue()


def _make_plain_zip() -> bytes:
    buf = io.BytesIO()
    with zipfile.ZipFile(buf, mode="w", compression=zipfile.ZIP_STORED) as zf:
        zf.writestr("notes.txt", "plain archive")
    return buf.getvalue()


PDF_BYTES = b"%PDF-1.7\n1 0 obj\n<<>>\nendobj\n%%EOF"
ZIP_BYTES = _make_plain_zip()
DOCX_BYTES = _make_valid_ooxml("word/document.xml")
XLSX_BYTES = _make_valid_ooxml("xl/workbook.xml")
EXE_MZ_BYTES = b"MZ\x90\x00\x03\x00\x00\x00\x04\x00\x00\x00\xff\xff\x00\x00"
ELF_BYTES = b"\x7fELF\x02\x01\x01\x00\x00\x00\x00\x00\x00\x00\x00\x00"


@asynccontextmanager
async def open_upload(
    content: bytes,
    filename: str,
    content_type: str,
    size: int | None = None,
) -> AsyncGenerator[UploadedFile, None]:
    spool = tempfile.SpooledTemporaryFile(max_size=max(len(content) + 16, 1024))  # noqa: SIM115
    spool.write(content)
    spool.seek(0)
    upload = UploadedFile(
        file=spool,
        filename=filename,
        content_type=content_type,
        size=size if size is not None else len(content),
    )
    try:
        yield upload
    finally:
        await upload.close()


def _build_multipart_body(
    boundary: str,
    *,
    fields: dict[str, str] | None = None,
    files: list[tuple[str, str, bytes, str | None]] | None = None,
) -> bytes:
    chunks: list[bytes] = []
    for name, value in (fields or {}).items():
        chunks.append(
            (
                f"--{boundary}\r\n"
                f'Content-Disposition: form-data; name="{name}"\r\n\r\n'
                f"{value}\r\n"
            ).encode()
        )
    for field_name, filename, content, content_type in files or []:
        header = (
            f"--{boundary}\r\n"
            f'Content-Disposition: form-data; name="{field_name}"; filename="{filename}"\r\n'
        )
        if content_type is not None:
            header += f"Content-Type: {content_type}\r\n"
        chunks.append((header + "\r\n").encode() + content + b"\r\n")
    chunks.append(f"--{boundary}--\r\n".encode())
    return b"".join(chunks)


def _create_upload_app(
    storage_root: str,
    *,
    max_file_size: int = 20 * 1024 * 1024,
    max_request_size: int = 25 * 1024 * 1024,
    memory_limit: int = 1024 * 1024,
    temp_dir: str | None = None,
) -> Application:
    uploads_cfg: dict[str, Any] = {
        "max_file_size": max_file_size,
        "max_request_size": max_request_size,
        "memory_limit": memory_limit,
    }
    if temp_dir is not None:
        uploads_cfg["temp_dir"] = temp_dir
    cfg = Config(
        {
            "filesystems": {
                "default": "local",
                "disks": {
                    "local": {
                        "driver": "local",
                        "root": storage_root,
                    }
                },
                "uploads": uploads_cfg,
            }
        }
    )
    app = Application(auto_discover_providers=False, max_body_size=max_request_size)
    app.container.instance(Config, cfg)
    app.container.instance(FilesystemManager, FilesystemManager(cfg))
    return app


@pytest.mark.asyncio
async def test_file_rule_and_uploaded_file_type_mapping() -> None:
    async with open_upload(PDF_BYTES, "doc.pdf", "application/pdf") as pdf:
        res_str = await validate({"doc": pdf}, {"doc": "required|file"})
        assert res_str.passes()
        assert res_str.validated()["doc"] is pdf

        res_cls = await validate({"doc": pdf}, {"doc": [required, UploadedFile]})
        assert res_cls.passes()

        res_helper = await validate({"doc": pdf}, {"doc": [required(), file()]})
        assert res_helper.passes()

    # Closed UploadedFile fails cleanly rather than raising ValueError on I/O
    res_closed = await validate({"doc": pdf}, {"doc": "required|file"})
    assert res_closed.fails()
    assert res_closed.errors["doc"] == ["The doc field must be a valid uploaded file."]

    for bad_val in ("not-a-file", 123, b"bytes", None, ["list"]):
        res_bad = await validate({"doc": bad_val}, {"doc": "file"})
        assert res_bad.fails()


@pytest.mark.asyncio
@pytest.mark.parametrize(
    ("content", "filename", "content_type"),
    [
        (JPEG_1X1_BYTES, "avatar.jpg", "image/jpeg"),
        (JPEG_1X1_BYTES, "AVATAR.JPG", "image/jpg"),
        (JPEG_1X1_BYTES, "avatar.jpeg", "application/octet-stream"),
        (JPEG_1X1_BYTES, "blob", "image/jpeg"),
        (PNG_1X1_BYTES, "avatar.png", "image/png"),
        (GIF89A_BYTES, "anim.gif", "image/gif"),
        (GIF87A_BYTES, "anim87.gif", "image/gif"),
        (WEBP_1X1_BYTES, "photo.webp", "image/webp"),
        (BMP_1X1_BYTES, "bitmap.bmp", "image/bmp"),
        (ICO_1X1_BYTES, "favicon.ico", "image/x-icon"),
        (TIFF_1X1_BYTES, "scan.tiff", "image/tiff"),
        (AVIF_BYTES, "modern.avif", "image/avif"),
        (HEIC_BYTES, "iphone.heic", "image/heic"),
    ],
)
async def test_image_rule_valid_formats_and_cursor_restoration(
    content: bytes,
    filename: str,
    content_type: str,
) -> None:
    async with open_upload(content, filename, content_type) as upload:
        # Advance cursor deliberately before validating to verify peek restores to 0
        await upload.read(4)
        res = await validate({"image": upload}, {"image": "required|image"})
        assert res.passes()
        validated = res.validated()
        assert validated.image is upload
        assert await validated.image.read() == content


@pytest.mark.asyncio
async def test_image_signature_and_container_header_vs_full_decoding_boundary() -> None:
    # 1. Malformed container headers / truncated signatures MUST be rejected by `image`
    malformed_headers: list[tuple[bytes, str, str]] = [
        # Truncated PNG IHDR chunk (< 33 bytes)
        (b"\x89PNG\r\n\x1a\n\x00\x00\x00\rIHDR\x00\x00\x00\x01", "trunc.png", "image/png"),
        # PNG IHDR with invalid CRC32 checksum
        (
            b"\x89PNG\r\n\x1a\n"
            + struct.pack(">I", 13)
            + b"IHDR"
            + struct.pack(">IIBBBBB", 1, 1, 8, 6, 0, 0, 0)
            + b"\xde\xad\xbe\xef",
            "bad_crc.png",
            "image/png",
        ),
        # PNG IHDR with 0 width
        (
            b"\x89PNG\r\n\x1a\n"
            + _png_chunk(b"IHDR", struct.pack(">IIBBBBB", 0, 1, 8, 6, 0, 0, 0)),
            "zero_dim.png",
            "image/png",
        ),
        # Bare 3-byte JPEG SOI prefix and invalid marker 0x00
        (b"\xff\xd8\xff", "bare_soi.jpg", "image/jpeg"),
        (b"\xff\xd8\xff\x00not_a_marker", "bad_marker.jpg", "image/jpeg"),
        # Truncated GIF header (LSD only, no GCT or blocks)
        (b"GIF89a\x01\x00\x01\x00\x80\x00\x00", "trunc.gif", "image/gif"),
        # Malformed WebP RIFF structures
        (b"RIFF\x18\x00\x00\x00XXXXVP8 ", "not_webp.webp", "image/webp"),
        (b"RIFF\x04\x00\x00\x00WEBP", "trunc_webp.webp", "image/webp"),
        (b"RIFF\x04\x00\x00\x00WEBPVP8 \x04\x00\x00\x00xxxx", "bad_size.webp", "image/webp"),
        (b"RIFF\x18\x00\x00\x00WEBPBAD \x04\x00\x00\x00xxxx", "bad_chunk.webp", "image/webp"),
    ]
    for payload, fname, mime in malformed_headers:
        async with open_upload(payload, fname, mime) as bad_img:
            res = await validate({"image": bad_img}, {"image": "image"})
            assert res.fails(), f"Expected malformed image header to fail: {fname}"

    # 2. Documented security boundary: bounded header/signature validation != full decoding.
    #    Files with valid leading signature + valid container header metadata but corrupted
    #    trailing compressed streams / later chunks still pass `image` because `ImageRule`
    #    inspects leading header bytes without loading/decoding full pixel bitstreams.
    valid_ihdr_only = (
        b"\x89PNG\r\n\x1a\n"
        + _png_chunk(b"IHDR", struct.pack(">IIBBBBB", 1, 1, 8, 6, 0, 0, 0))
        + b"\x00\x00\x00\x10IDATcorrupted_crc_and_stream"
    )
    jpeg_header_bad_scan = (
        b"\xff\xd8\xff\xe0\x00\x10JFIF\x00\x01\x01\x00\x00\x01\x00\x01\x00\x00"
        b"\xff\xda_malformed_scan_without_eoi"
    )
    gif_header_incomplete_block = (
        b"GIF89a\x01\x00\x01\x00\x80\x00\x00"
        b"\xff\xff\xff\x00\x00\x00"
        b",\x00\x00\x00\x00"  # incomplete image descriptor block
    )
    for payload, fname, mime in (
        (valid_ihdr_only, "bad_idat.png", "image/png"),
        (jpeg_header_bad_scan, "bad_scan.jpg", "image/jpeg"),
        (gif_header_incomplete_block, "incomplete_block.gif", "image/gif"),
    ):
        async with open_upload(payload, fname, mime) as header_ok:
            res = await validate({"image": header_ok}, {"image": "image"})
            assert res.passes(), f"Expected bounded header check to pass: {fname}"


@pytest.mark.asyncio
async def test_image_rule_anti_spoofing_and_svg_opt_in() -> None:
    cases: list[tuple[bytes, str, str]] = [
        (b"plain text pretending to be jpg", "fake.jpg", "image/jpeg"),
        (b"", "empty.png", "image/png"),
        (b"\xff\xd8", "truncated.jpg", "image/jpeg"),
        (EXE_MZ_BYTES, "payload.jpg", "image/jpeg"),
        (ELF_BYTES, "payload.png", "image/png"),
        (GIF89A_BYTES + b"<?php system($_GET['c']); ?>", "shell.php", "image/gif"),
        (PNG_1X1_BYTES, "renamed.jpg", "image/jpeg"),
        (PNG_1X1_BYTES, "spoofed_mime.png", "text/html"),
        (PDF_BYTES, "doc.pdf", "application/pdf"),
    ]
    for content, filename, content_type in cases:
        async with open_upload(content, filename, content_type) as upload:
            res = await validate({"image": upload}, {"image": "image"})
            assert res.fails(), f"Expected failure for {filename} ({content_type})"
            assert res.errors["image"] == ["The image field must be an image."]

    # SVG rejected by default (XSS prevention), allowed when opted in
    async with open_upload(SVG_BYTES, "vector.svg", "image/svg+xml") as svg:
        res_default = await validate({"image": svg}, {"image": "image"})
        assert res_default.fails()

        res_opt_str = await validate({"image": svg}, {"image": "image:allow_svg"})
        assert res_opt_str.passes()

        res_opt_helper = await validate({"image": svg}, {"image": [image(allow_svg=True)]})
        assert res_opt_helper.passes()

    # HTML/script payload disguised as .svg must still fail even with allow_svg=True
    async with open_upload(b"<html><script>alert(1)</script></html>", "xss.svg", "image/svg+xml") as bad_svg:
        res_bad_svg = await validate({"image": bad_svg}, {"image": "image:allow_svg"})
        assert res_bad_svg.fails()


@pytest.mark.asyncio
async def test_mimes_rule_formats_ooxml_isolation_and_text_utf8_boundary() -> None:
    # 1. Image mimes filter excludes WebP when only jpg,jpeg,png,gif allowed
    async with open_upload(WEBP_1X1_BYTES, "photo.webp", "image/webp") as webp:
        res_webp = await validate({"image": webp}, {"image": "mimes:jpg,jpeg,png,gif"})
        assert res_webp.fails()
        assert res_webp.errors["image"] == [
            "The image field must be a file of type: jpg, jpeg, png, gif."
        ]

    # 2. OOXML docx vs generic zip isolation (plain ZIP renamed to .docx MUST be rejected)
    docx_mime = "application/vnd.openxmlformats-officedocument.wordprocessingml.document"
    async with open_upload(DOCX_BYTES, "report.docx", docx_mime) as docx:
        assert (await validate({"doc": docx}, {"doc": "mimes:docx"})).passes()
        assert (await validate({"doc": docx}, {"doc": f"mimetypes:{docx_mime}"})).passes()
        assert (await validate({"doc": docx}, {"doc": "mimes:zip"})).fails()

    async with open_upload(ZIP_BYTES, "fake.docx", "application/zip") as fake_docx:
        assert (await validate({"doc": fake_docx}, {"doc": "mimes:docx"})).fails()
        assert (await validate({"doc": fake_docx}, {"doc": f"mimetypes:{docx_mime}"})).fails()

    async with open_upload(XLSX_BYTES, "sheet.xlsx", "application/zip") as xlsx:
        assert (await validate({"doc": xlsx}, {"doc": "mimes:xlsx"})).passes()
        assert (await validate({"doc": xlsx}, {"doc": "mimes:docx"})).fails()

    async with open_upload(ZIP_BYTES, "archive.zip", "application/zip") as zip_file:
        assert (await validate({"doc": zip_file}, {"doc": "mimes:zip"})).passes()
        assert (await validate({"doc": zip_file}, {"doc": "mimes:docx"})).fails()

    # 3. Text CSV with multi-byte UTF-8 character straddling 512-byte and 4096-byte peek boundaries
    for pad_len in (511, 4095):
        prefix = b"a" * pad_len + "é".encode() + b",row\n"
        async with open_upload(prefix, "data.csv", "text/csv") as csv_file:
            assert (await validate({"csv": csv_file}, {"csv": [mimes("csv", "txt")]})).passes()

    # 4. Binary / executable bytes disguised as .csv fail UTF-8 / NUL checks
    async with open_upload(b"col1,col2\x00\xff\xfe", "evil.csv", "text/csv") as bad_csv:
        assert (await validate({"csv": bad_csv}, {"csv": "mimes:csv"})).fails()
    async with open_upload(EXE_MZ_BYTES, "evil.txt", "text/plain") as bad_txt:
        assert (await validate({"txt": bad_txt}, {"txt": "mimes:txt"})).fails()

    # 5. Custom unknown format passes when non-executable and extension matches, fails on spoofed PNG/MZ
    async with open_upload(b"\xaa\xbb\xcccustom", "data.xyz", "application/x-custom") as custom:
        assert (await validate({"f": custom}, {"f": "mimes:xyz"})).passes()
    async with open_upload(PNG_1X1_BYTES, "fake.xyz", "application/x-custom") as fake_xyz:
        assert (await validate({"f": fake_xyz}, {"f": "mimes:xyz"})).fails()


@pytest.mark.asyncio
async def test_mimetypes_and_extensions_rules() -> None:
    async with open_upload(JPEG_1X1_BYTES, "photo.jpeg", "image/jpeg") as jpeg:
        assert (await validate({"f": jpeg}, {"f": "mimetypes:image/jpeg,image/png"})).passes()
        assert (await validate({"f": jpeg}, {"f": [mimetypes("image/*")]})).passes()
        assert (await validate({"f": jpeg}, {"f": "mimetypes:image/png"})).fails()
        # Strict filename extension check vs JPEG alias
        assert (await validate({"f": jpeg}, {"f": [extensions("jpg")]})).fails()
        assert (await validate({"f": jpeg}, {"f": "extensions:jpg,jpeg"})).passes()

    # Plain text claiming Content-Type: image/png must fail mimetypes:image/* and mimetypes:image/png
    async with open_upload(b"plain text", "fake.png", "image/png") as fake_png:
        assert (await validate({"f": fake_png}, {"f": "mimetypes:image/*"})).fails()
        assert (await validate({"f": fake_png}, {"f": "mimetypes:image/png"})).fails()

    # GIF polyglot named .php fails mimetypes:image/gif
    async with open_upload(GIF89A_BYTES, "shell.php", "image/gif") as polyglot:
        assert (await validate({"f": polyglot}, {"f": "mimetypes:image/gif"})).fails()


@pytest.mark.asyncio
async def test_file_size_boundaries_io_errors_and_non_seekable_streams() -> None:
    # 1. Empty 0-byte file boundaries
    async with open_upload(b"", "empty.txt", "text/plain") as empty_file:
        assert (await validate({"f": empty_file}, {"f": "file"})).passes()
        assert (await validate({"f": empty_file}, {"f": "max:2048"})).passes()
        assert (await validate({"f": empty_file}, {"f": "min:1"})).fails()
        assert (await validate({"f": empty_file}, {"f": "min:1B"})).fails()
        assert (await validate({"f": empty_file}, {"f": "image"})).fails()
        assert (await validate({"f": empty_file}, {"f": "mimes:jpg,png"})).fails()

    # 2. Exact 1 KB (1024 B) vs 1023 B vs 1025 B
    for size_bytes, min_ok, max_ok in ((1023, False, True), (1024, True, True), (1025, True, False)):
        async with open_upload(b"x" * size_bytes, "chunk.txt", "text/plain") as f_kb:
            assert (await validate({"f": f_kb}, {"f": "min:1"})).passes() is min_ok
            assert (await validate({"f": f_kb}, {"f": "max:1"})).passes() is max_ok
            assert (await validate({"f": f_kb}, {"f": "between:1,1"})).passes() is (min_ok and max_ok)

    # 3. 1 byte below, exactly at, and 1 byte above 2048 KB (2 MiB) + cursor preservation
    below_2048_kb = JPEG_1X1_BYTES + b"0" * (2048 * 1024 - 1 - len(JPEG_1X1_BYTES))
    exact_2048_kb = below_2048_kb + b"0"
    over_2048_kb = exact_2048_kb + b"1"

    async with open_upload(below_2048_kb, "below.jpg", "image/jpeg") as f_below:
        await f_below.read(10)
        res_below = await validate({"image": f_below}, {"image": "nullable|image|mimes:jpg,jpeg,png,gif|max:2048"})
        assert res_below.passes()
        assert await f_below.read() == below_2048_kb

    async with open_upload(exact_2048_kb, "exact.jpg", "image/jpeg") as ok_file:
        res_ok = await validate({"image": ok_file}, {"image": "nullable|image|mimes:jpg,jpeg,png,gif|max:2048"})
        assert res_ok.passes()
        assert await ok_file.read() == exact_2048_kb

    async with open_upload(over_2048_kb, "too_big.jpg", "image/jpeg") as big_file:
        res_big = await validate({"image": big_file}, {"image": "nullable|image|mimes:jpg,jpeg,png,gif|max:2048"})
        assert res_big.fails()
        assert res_big.errors["image"] == ["The image field must not be greater than 2048 kilobytes."]

    # 4. Spoofed declared size (10 bytes) with actual > 2048 KB must still fail
    async with open_upload(over_2048_kb, "spoof_size.jpg", "image/jpeg", size=10) as spoofed:
        assert (await validate({"image": spoofed}, {"image": "max:2048"})).fails()

    # 5. Explicit size units & scalar safety
    async with open_upload(b"x" * 1536, "doc.txt", "text/plain") as mid_file:
        assert (await validate({"f": mid_file}, {"f": "min:1KB|max:2KB"})).passes()
        assert (await validate({"f": mid_file}, {"f": "between:1KB,2KB"})).passes()
        assert (await validate({"f": mid_file}, {"f": "between:1,2"})).passes()
        res_min_fail = await validate({"f": mid_file}, {"f": [min_("2KB")]})
        assert res_min_fail.errors["f"] == ["The f field must be at least 2KB."]
        res_max_fail = await validate({"f": mid_file}, {"f": [max_("1KB")]})
        assert res_max_fail.errors["f"] == ["The f field must not be greater than 1KB."]

    assert (await validate({"s": "hello"}, {"s": "max:2MB"})).fails()
    assert MinRule(3).validate("s", "hello", {}) is True
    assert MaxRule(5).validate("s", "hello", {}) is True
    assert BetweenRule(1, 5).validate("s", "hello", {}) is True

    # 6. Underlying stream raising OSError -> fails cleanly instead of crashing
    class _BrokenStream:
        closed: bool = False

        def seek(self, offset: int, whence: int = 0) -> int:
            raise OSError("disk read failure")

        def read(self, size: int = -1) -> bytes:
            raise OSError("disk read failure")

    broken_upload = UploadedFile(file=_BrokenStream(), filename="broken.png", content_type="image/png", size=100)  # type: ignore[arg-type]
    assert (await validate({"image": broken_upload}, {"image": "image"})).fails()
    assert (await validate({"image": broken_upload}, {"image": "mimes:png"})).fails()
    assert (await validate({"image": broken_upload}, {"image": "max:2048"})).fails()

    # 7. Non-seekable stream -> fails closed without consuming stream contents
    class _NonSeekableStream(io.RawIOBase):
        def __init__(self, payload: bytes) -> None:
            self._buf = io.BytesIO(payload)
            self.consumed = False

        def seekable(self) -> bool:
            return False

        def seek(self, offset: int, whence: int = 0) -> int:
            raise io.UnsupportedOperation("underlying stream is not seekable")

        def read(self, size: int = -1) -> bytes:
            self.consumed = True
            return self._buf.read(size)

    raw_non_seekable = _NonSeekableStream(PNG_1X1_BYTES)
    non_seek_upload = UploadedFile(file=raw_non_seekable, filename="stream.png", content_type="image/png", size=len(PNG_1X1_BYTES))  # type: ignore[arg-type]
    assert (await validate({"image": non_seek_upload}, {"image": "image|max:2048"})).fails()
    assert raw_non_seekable.consumed is False


@pytest.mark.asyncio
async def test_rule_interactions_nullable_required_sometimes_and_file_fail_safety() -> None:
    # 1. Order-independent required + nullable precedence: required always wins on absent/None/""
    for rule_expr in ("nullable|required|image", "required|nullable|image"):
        assert (await validate({}, {"image": rule_expr})).fails()
        assert (await validate({"image": None}, {"image": rule_expr})).fails()
        assert (await validate({"image": ""}, {"image": rule_expr})).fails()
        async with open_upload(PNG_1X1_BYTES, "ok.png", "image/png") as png:
            assert (await validate({"image": png}, {"image": rule_expr})).passes()

    # 2. sometimes rule semantics (absent -> skip, present -> validate remaining rules)
    assert isinstance(sometimes(), SometimesRule)
    assert (await validate({}, {"image": "sometimes|image"})).passes()
    assert (await validate({}, {"image": "sometimes|required|image"})).passes()
    assert (await validate({"image": None}, {"image": "sometimes|image"})).fails()
    assert (await validate({"image": ""}, {"image": "sometimes|image"})).fails()
    assert (await validate({"image": None}, {"image": "sometimes|nullable|image"})).passes()
    assert (await validate({"image": ""}, {"image": "sometimes|nullable|image"})).passes()
    assert (await validate({"image": ""}, {"image": "sometimes|required|image"})).fails()
    async with open_upload(PNG_1X1_BYTES, "ok.png", "image/png") as png:
        assert (await validate({"image": png}, {"image": "sometimes|required|image"})).passes()

    # 3. Failed `file` rule prevents subsequent file-specific rules from crashing (with and without bail)
    for bad_input in (None, "not-a-file", 42):
        res_no_bail = await validate(
            {"image": bad_input},
            {"image": "file|image|mimes:jpg,png|mimetypes:image/png|extensions:png|max:2048"},
        )
        assert res_no_bail.fails()
        assert "The image field must be a valid uploaded file." in res_no_bail.errors["image"]

        res_bail = await validate(
            {"image": bad_input},
            {"image": "bail|file|image|mimes:jpg,png|max:2048"},
        )
        assert res_bail.fails()
        assert res_bail.errors["image"] == ["The image field must be a valid uploaded file."]


@pytest.mark.asyncio
async def test_mime_and_extension_consistency_edge_cases() -> None:
    # 1. Leading dots in rule args + uppercase extensions + multiple extensions
    async with open_upload(JPEG_1X1_BYTES, "photo.backup.JPG", "image/jpeg") as multi_ext:
        assert (await validate({"f": multi_ext}, {"f": "image|mimes:.jpg,.png|extensions:.JPG,.png"})).passes()

    # Polyglot double extension ending in .php rejected
    async with open_upload(JPEG_1X1_BYTES, "photo.jpg.php", "image/jpeg") as polyglot_double:
        assert (await validate({"f": polyglot_double}, {"f": "image"})).fails()
        assert (await validate({"f": polyglot_double}, {"f": "mimes:jpg"})).fails()
        assert (await validate({"f": polyglot_double}, {"f": "extensions:jpg"})).fails()

    # Dotfile ".png" has no extension per posixpath/splitext -> fails extensions:png
    async with open_upload(PNG_1X1_BYTES, ".png", "image/png") as dotfile:
        assert (await validate({"f": dotfile}, {"f": "extensions:png"})).fails()

    # 2. Missing filename (`filename=""`) with valid image bytes + MIME passes image/mimes, fails extensions
    async with open_upload(JPEG_1X1_BYTES, "", "image/jpeg") as no_name:
        assert (await validate({"f": no_name}, {"f": "image|mimes:jpg|mimetypes:image/jpeg"})).passes()
        assert (await validate({"f": no_name}, {"f": "extensions:jpg"})).fails()

    # 3. Missing declared content_type (`""`) validates from actual magic bytes + extension
    async with open_upload(PNG_1X1_BYTES, "avatar.png", "") as no_ct:
        assert (await validate({"f": no_ct}, {"f": "image|mimes:png|mimetypes:image/png"})).passes()

    # 4. MIME aliases: image/pjpeg, image/x-png, image/x-ms-bmp, image/vnd.microsoft.icon
    alias_cases = [
        (JPEG_1X1_BYTES, "a.jpg", "image/pjpeg", "image|mimes:jpg|mimetypes:image/jpeg"),
        (PNG_1X1_BYTES, "b.png", "image/x-png", "image|mimes:png|mimetypes:image/png"),
        (BMP_1X1_BYTES, "c.bmp", "image/x-ms-bmp", "image|mimes:bmp|mimetypes:image/bmp"),
        (ICO_1X1_BYTES, "d.ico", "image/vnd.microsoft.icon", "image|mimes:ico|mimetypes:image/x-icon"),
    ]
    for content, fname, alias_ct, rule_str in alias_cases:
        async with open_upload(content, fname, alias_ct) as alias_up:
            assert (await validate({"f": alias_up}, {"f": rule_str})).passes(), alias_ct

    # 5. Incorrect syntactically valid MIME type rejected (JPEG pretending to be image/png, PNG pretending to be text/plain)
    async with open_upload(JPEG_1X1_BYTES, "a.jpg", "image/png") as mismatch_1:
        assert (await validate({"f": mismatch_1}, {"f": "image"})).fails()
        assert (await validate({"f": mismatch_1}, {"f": "mimes:jpg,png"})).fails()
    async with open_upload(PNG_1X1_BYTES, "b.png", "text/plain") as mismatch_2:
        assert (await validate({"f": mismatch_2}, {"f": "image"})).fails()
        assert (await validate({"f": mismatch_2}, {"f": "mimetypes:image/*"})).fails()

    # 6. Multipart upload omitting part Content-Type header defaults file part to octet-stream (not text/plain)
    with tempfile.TemporaryDirectory() as storage_root:
        app = _create_upload_app(storage_root)

        @app.post("/no-part-ct")
        async def upload_no_ct(request: Request) -> Response:
            validated = await request.validate({"image": "required|image|mimes:jpg,jpeg,png,gif|max:2048"})
            return json_response({"filename": validated.image.filename, "ct": validated.image.content_type})

        boundary = "----MissingPartCTBoundary"
        mp_body = _build_multipart_body(
            boundary,
            files=[("image", "no_ct.png", PNG_1X1_BYTES, None)],
        )
        async with TestClient(app) as client:
            res = await client.post(
                "/no-part-ct",
                data=mp_body,
                headers={"content-type": f"multipart/form-data; boundary={boundary}"},
            )
            res.assert_ok()
            assert res.json() == {"filename": "no_ct.png", "ct": "application/octet-stream"}


@pytest.mark.asyncio
async def test_canonical_rule_dsl_nullable_and_rule_order_independence() -> None:
    schema = {"image": "nullable|image|mimes:jpg,jpeg,png,gif|max:2048"}

    res_omitted = await validate({}, schema)
    assert res_omitted.passes()
    vd_omitted = res_omitted.validated()
    assert "image" not in vd_omitted
    assert vd_omitted.image is None

    res_none = await validate({"image": None}, schema)
    assert res_none.passes()
    assert res_none.validated()["image"] is None

    res_empty = await validate({"image": ""}, schema)
    assert res_empty.passes()
    assert res_empty.validated()["image"] is None
    assert res_empty.validated().image is None

    res_helper_empty = await validate(
        {"image": ""},
        {"image": [nullable(), image(), mimes("jpg", "jpeg", "png", "gif"), max_(2048)]},
    )
    assert res_helper_empty.passes()
    assert res_helper_empty.validated()["image"] is None

    res_str_empty = await validate({"bio": ""}, {"bio": "nullable|str|min:5"})
    assert res_str_empty.passes()
    assert res_str_empty.validated()["bio"] == ""

    async with open_upload(PNG_1X1_BYTES, "ok.png", "image/png") as png:
        reordered = await validate(
            {"image": png},
            {"image": "max:2048|mimes:jpg,jpeg,png,gif|image|nullable"},
        )
        assert reordered.passes()
        assert reordered.validated().image is png

    res_bad_str = await validate({"image": "not-an-image"}, schema)
    assert res_bad_str.fails()
    assert "The image field must be an image." in res_bad_str.errors["image"]


def test_strict_colon_syntax_and_configuration_errors() -> None:
    registry = RuleRegistry()

    for bad_delim in ("max=2048", "mimes=jpg,png", "min=1", "between=1,10"):
        with pytest.raises(ValueError, match="Unknown validation rule"):
            registry.parse_rules(bad_delim)

    for bad_cfg in (
        "mimes",
        "mimes:",
        "mimes:   ",
        "mimetypes",
        "mimetypes:",
        "mimetypes:jpg",
        "extensions",
        "extensions:",
        "image:unknown_opt",
        "max:",
        "max:abc",
        "min:abc",
        "between:10,2MB",
        "between:5MB,1MB",
    ):
        with pytest.raises(ConfigurationError):
            registry.parse_rules(bad_cfg)


@pytest.mark.asyncio
async def test_http_request_validate_multipart_store_and_empty_file_input() -> None:
    with tempfile.TemporaryDirectory() as storage_root:
        app = _create_upload_app(storage_root)

        @app.post("/avatars")
        async def upload_avatar(request: Request) -> Response:
            validated = await request.validate(
                {
                    "title": "required|str|min:2",
                    "image": "nullable|image|mimes:jpg,jpeg,png,gif|max:2048",
                }
            )
            stored_path: str | None = None
            if validated.image is not None:
                stored_path = await validated.image.store("avatars")
            return json_response(
                {
                    "title": validated.title,
                    "has_image": validated.image is not None,
                    "stored_path": stored_path,
                },
                status_code=201,
            )

        @app.post("/avatars/required")
        async def upload_required(request: Request) -> Response:
            validated = await request.validate({"image": "required|image"})
            return json_response({"filename": validated.image.filename})

        @app.post("/avatars/sometimes")
        async def upload_sometimes(request: Request) -> Response:
            validated = await request.validate({"image": "sometimes|required|image"})
            return json_response({"has_image": validated.get("image") is not None})

        boundary = "----SwiftPYUploadRuleBoundary"
        headers = {"content-type": f"multipart/form-data; boundary={boundary}"}

        async with TestClient(app) as client:
            ok_body = _build_multipart_body(
                boundary,
                fields={"title": "Profile Avatar"},
                files=[("image", "avatar.png", PNG_1X1_BYTES, "image/png")],
            )
            res_ok = await client.post("/avatars", query={"image": "bad"}, data=ok_body, headers=headers)
            assert res_ok.status_code == 201
            payload = res_ok.json()
            assert payload["has_image"] is True
            assert payload["stored_path"].startswith("avatars/")
            assert (Path(storage_root) / payload["stored_path"]).read_bytes() == PNG_1X1_BYTES

            empty_body = _build_multipart_body(
                boundary,
                fields={"title": "No Image"},
                files=[("image", "", b"", "application/octet-stream")],
            )
            res_empty = await client.post("/avatars", data=empty_body, headers=headers)
            assert res_empty.status_code == 201
            assert res_empty.json() == {"title": "No Image", "has_image": False, "stored_path": None}

            only_empty_file = _build_multipart_body(
                boundary,
                files=[("image", "", b"", "application/octet-stream")],
            )
            res_req_empty = await client.post("/avatars/required", data=only_empty_file, headers=headers)
            assert res_req_empty.status_code == 422
            assert res_req_empty.json() == {"errors": {"image": ["The image field is required."]}}

            res_sometimes_empty = await client.post("/avatars/sometimes", data=only_empty_file, headers=headers)
            assert res_sometimes_empty.status_code == 200
            assert res_sometimes_empty.json() == {"has_image": False}

            webp_body = _build_multipart_body(
                boundary,
                fields={"title": "WebP Upload"},
                files=[("image", "avatar.webp", WEBP_1X1_BYTES, "image/webp")],
            )
            res_webp = await client.post("/avatars", data=webp_body, headers=headers)
            assert res_webp.status_code == 422
            assert "image" in res_webp.json()["errors"]

            oversized_jpg = JPEG_1X1_BYTES + b"Z" * (2048 * 1024 + 1 - len(JPEG_1X1_BYTES))
            big_body = _build_multipart_body(
                boundary,
                fields={"title": "Too Big"},
                files=[("image", "huge.jpg", oversized_jpg, "image/jpeg")],
            )
            res_big = await client.post("/avatars", data=big_body, headers=headers)
            assert res_big.status_code == 422
            assert res_big.json()["errors"]["image"] == [
                "The image field must not be greater than 2048 kilobytes."
            ]


@pytest.mark.asyncio
async def test_http_upload_limits_and_temp_file_cleanup(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    tracked_spools: list[tempfile.SpooledTemporaryFile[bytes]] = []
    real_open_spool = upload_handlers._open_part_spool

    def _spy_open_spool(
        memory_limit: int,
        temp_dir: str | None,
    ) -> tempfile.SpooledTemporaryFile[bytes]:
        spool = real_open_spool(memory_limit, temp_dir)
        tracked_spools.append(spool)
        return spool

    monkeypatch.setattr(upload_handlers, "_open_part_spool", _spy_open_spool)

    with tempfile.TemporaryDirectory() as storage_root, tempfile.TemporaryDirectory() as temp_dir:
        app = _create_upload_app(
            storage_root,
            max_file_size=1024,
            max_request_size=2048,
            memory_limit=256,
            temp_dir=temp_dir,
        )
        class LimitedUploadForm(FormRequest):
            def rules(self) -> dict[str, Any]:
                return {"image": "required|image|mimes:png|max:1"}

        inline_completed = 0
        form_entered = 0

        @app.post("/limited-upload")
        async def limited_upload(request: Request) -> Response:
            nonlocal inline_completed
            validated = await request.validate({"image": "required|image|mimes:png|max:1"})
            inline_completed += 1
            return json_response({"filename": validated.image.filename}, status_code=201)

        @app.post("/limited-form-upload")
        async def limited_form_upload(form: LimitedUploadForm) -> Response:
            nonlocal form_entered
            form_entered += 1
            return json_response({"ok": True}, status_code=201)

        @app.post("/boom-upload")
        async def boom_upload(request: Request) -> Response:
            await request.file("image")
            raise RuntimeError("unexpected downstream failure")

        @app.post("/cancel-upload")
        async def cancel_upload(request: Request) -> Response:
            await request.file("image")
            raise asyncio.CancelledError

        boundary = "----LimitTestBoundary"
        headers = {"content-type": f"multipart/form-data; boundary={boundary}"}

        async with TestClient(app) as client:
            # 1. Single file exceeding max_file_size (1024 B) -> HTTP 413 on both inline & FormRequest
            over_file = PNG_1X1_BYTES + b"A" * 1200
            res_file_limit = await client.post(
                "/limited-upload",
                data=_build_multipart_body(boundary, files=[("image", "over.png", over_file, "image/png")]),
                headers=headers,
            )
            assert res_file_limit.status_code == 413
            assert "detail" in res_file_limit.json()
            assert inline_completed == 0
            assert tracked_spools and all(s.closed for s in tracked_spools)

            tracked_spools.clear()
            res_form_file_limit = await client.post(
                "/limited-form-upload",
                data=_build_multipart_body(boundary, files=[("image", "over.png", over_file, "image/png")]),
                headers=headers,
            )
            assert res_form_file_limit.status_code == 413
            assert form_entered == 0
            assert tracked_spools and all(s.closed for s in tracked_spools)

            # 2. Request exceeding aggregate max_request_size (2048 B) -> HTTP 413
            tracked_spools.clear()
            huge_text = "T" * 2100
            res_req_limit = await client.post(
                "/limited-form-upload",
                data=_build_multipart_body(
                    boundary,
                    fields={"notes": huge_text},
                    files=[("image", "small.png", PNG_1X1_BYTES + b"X" * 300, "image/png")],
                ),
                headers=headers,
            )
            assert res_req_limit.status_code == 413
            assert form_entered == 0
            assert all(s.closed for s in tracked_spools)

            # 3a. Multiple individually valid files (3 x 750 B, each <= 1024 B) exceeding aggregate 2048 B -> HTTP 413
            tracked_spools.clear()
            part_payload = PNG_1X1_BYTES + b"B" * (750 - len(PNG_1X1_BYTES))
            agg_body = _build_multipart_body(
                boundary,
                files=[
                    ("images", "one.png", part_payload, "image/png"),
                    ("images", "two.png", part_payload, "image/png"),
                    ("images", "three.png", part_payload, "image/png"),
                ],
            )
            res_agg_limit = await client.post(
                "/limited-form-upload",
                data=agg_body,
                headers=headers,
            )
            assert res_agg_limit.status_code == 413
            assert form_entered == 0
            assert tracked_spools == []
            assert all(s.closed for s in tracked_spools)

            # 3b. Chunked ASGI delivery without Content-Length spills parts 1 & 2 before hitting 2048 B -> HTTP 413
            tracked_spools.clear()
            chunk_size = 300
            chunks = [agg_body[i : i + chunk_size] for i in range(0, len(agg_body), chunk_size)]
            chunk_idx = 0
            streamed_status: int | None = None
            streamed_body = bytearray()

            async def _chunked_receive() -> dict[str, Any]:
                nonlocal chunk_idx
                if chunk_idx < len(chunks):
                    chunk = chunks[chunk_idx]
                    chunk_idx += 1
                    return {
                        "type": "http.request",
                        "body": chunk,
                        "more_body": chunk_idx < len(chunks),
                    }
                return {"type": "http.disconnect"}

            async def _capture_send(message: dict[str, Any]) -> None:
                nonlocal streamed_status
                if message["type"] == "http.response.start":
                    streamed_status = int(message["status"])
                elif message["type"] == "http.response.body":
                    streamed_body.extend(message.get("body", b""))

            chunked_scope: dict[str, Any] = {
                "type": "http",
                "asgi": {"version": "3.0"},
                "http_version": "1.1",
                "method": "POST",
                "scheme": "http",
                "path": "/limited-form-upload",
                "raw_path": b"/limited-form-upload",
                "query_string": b"",
                "headers": [(b"content-type", headers["content-type"].encode("latin-1"))],
                "client": ("127.0.0.1", 12345),
                "server": ("testserver", 80),
            }
            await app(chunked_scope, _chunked_receive, _capture_send)
            assert streamed_status == 413
            assert "detail" in json.loads(streamed_body.decode("utf-8"))
            assert form_entered == 0
            assert len(tracked_spools) >= 2
            assert all(s.closed for s in tracked_spools)
            assert list(Path(temp_dir).iterdir()) == []

            # 4. Validation failure (422) closes spilled temp file cleanly
            tracked_spools.clear()
            spilled_non_image = b"not-an-image-" * 40  # > 256 B memory_limit -> spills to temp_dir
            res_422 = await client.post(
                "/limited-upload",
                data=_build_multipart_body(boundary, files=[("image", "bad.png", spilled_non_image, "image/png")]),
                headers=headers,
            )
            assert res_422.status_code == 422
            assert inline_completed == 0
            assert len(tracked_spools) == 1
            assert tracked_spools[0].closed

            # 5. Success (201) closes temp file cleanly after response completes
            tracked_spools.clear()
            spilled_valid_png = PNG_1X1_BYTES + b"\x00" * 300  # > 256 B memory_limit, <= 1024 B max_file_size
            res_201 = await client.post(
                "/limited-upload",
                data=_build_multipart_body(boundary, files=[("image", "ok.png", spilled_valid_png, "image/png")]),
                headers=headers,
            )
            assert res_201.status_code == 201
            assert inline_completed == 1
            assert len(tracked_spools) == 1
            assert tracked_spools[0].closed

            # 6. Unhandled handler exception (500) closes temp file cleanly
            tracked_spools.clear()
            res_500 = await client.post(
                "/boom-upload",
                data=_build_multipart_body(boundary, files=[("image", "ok.png", spilled_valid_png, "image/png")]),
                headers=headers,
            )
            assert res_500.status_code == 500
            assert len(tracked_spools) == 1
            assert tracked_spools[0].closed

            # 7. Task cancellation (CancelledError) inside handler still closes temp file via Application finally
            tracked_spools.clear()
            with contextlib.suppress(asyncio.CancelledError):
                await client.post(
                    "/cancel-upload",
                    data=_build_multipart_body(boundary, files=[("image", "ok.png", spilled_valid_png, "image/png")]),
                    headers=headers,
                )
            assert len(tracked_spools) == 1
            assert tracked_spools[0].closed

        assert list(Path(temp_dir).iterdir()) == []


@pytest.mark.asyncio
async def test_http_form_request_and_schema_multipart_uploads() -> None:
    class ProfilePhotoSchema(BaseSchema):
        display_name: str
        image: UploadedFile | None = None
        is_admin: bool = False

    class ProfilePhotoRequest(FormRequest[ProfilePhotoSchema]):
        def rules(self) -> dict[str, Any]:
            return {
                "display_name": "required|str|min:2",
                "image": "nullable|image|mimes:jpg,jpeg,png,gif|max:2048",
            }

        def messages(self) -> dict[str, str]:
            return {
                "image.image": "Please upload a real image file.",
                "image.mimes": "Only JPG, PNG, and GIF images are allowed.",
            }

    class OptionalPhotoSchema(BaseSchema):
        display_name: str | None = None
        image: UploadedFile | None = None

    class NullableOnlyPhotoRequest(FormRequest[OptionalPhotoSchema]):
        def rules(self) -> dict[str, Any]:
            return {
                "display_name": "nullable|str",
                "image": "nullable|image|mimes:jpg,jpeg,png,gif|max:2048",
            }

    with tempfile.TemporaryDirectory() as storage_root:
        app = _create_upload_app(storage_root)

        @app.post("/profile/photo")
        async def save_photo(form: ProfilePhotoRequest) -> Response:
            dto = form.validated()
            assert isinstance(dto, ProfilePhotoSchema)
            assert dto.is_admin is False
            stored = await dto.image.store("profiles") if dto.image is not None else None
            return json_response(
                {
                    "display_name": dto.display_name,
                    "stored": stored,
                    "is_admin": dto.is_admin,
                }
            )

        @app.post("/profile/optional")
        async def optional_photo(form: NullableOnlyPhotoRequest) -> Response:
            dto = form.validated()
            return json_response({"has_image": dto.image is not None})

        boundary = "----SwiftPYFormRequestBoundary"
        headers = {"content-type": f"multipart/form-data; boundary={boundary}"}

        async with TestClient(app) as client:
            valid_mp = _build_multipart_body(
                boundary,
                fields={"display_name": "Ada Lovelace", "is_admin": "true"},
                files=[("image", "ada.gif", GIF89A_BYTES, "image/gif")],
            )
            res_ok = await client.post("/profile/photo", data=valid_mp, headers=headers)
            res_ok.assert_ok()
            body_ok = res_ok.json()
            assert body_ok["display_name"] == "Ada Lovelace"
            assert body_ok["is_admin"] is False
            assert (Path(storage_root) / body_ok["stored"]).read_bytes() == GIF89A_BYTES

            bad_img_mp = _build_multipart_body(
                boundary,
                fields={"display_name": "Ada"},
                files=[("image", "ada.jpg", b"not-a-jpg", "image/jpeg")],
            )
            res_bad = await client.post("/profile/photo", data=bad_img_mp, headers=headers)
            assert res_bad.status_code == 422
            assert res_bad.json()["errors"]["image"] == [
                "Please upload a real image file.",
                "Only JPG, PNG, and GIF images are allowed.",
            ]

            empty_only = _build_multipart_body(
                boundary,
                files=[("image", "", b"", "application/octet-stream")],
            )
            res_opt = await client.post("/profile/optional", data=empty_only, headers=headers)
            res_opt.assert_ok()
            assert res_opt.json() == {"has_image": False}


@pytest.mark.asyncio
async def test_wildcard_multiple_images_and_concurrent_isolation() -> None:
    class GalleryUploadRequest(FormRequest):
        def rules(self) -> dict[str, Any]:
            return {
                "images": "required",
                "images.*": "required|image|mimes:jpg,jpeg,png,gif|max:2048",
            }

    with tempfile.TemporaryDirectory() as storage_root:
        app = _create_upload_app(storage_root)

        @app.post("/gallery")
        async def upload_gallery(form: GalleryUploadRequest) -> Response:
            data = form.validated()
            filenames = [img.filename for img in data.images]
            contents = [len(await img.read()) for img in data.images]
            return json_response({"filenames": filenames, "sizes": contents})

        boundary = "----SwiftPYGalleryBoundary"
        headers = {"content-type": f"multipart/form-data; boundary={boundary}"}

        async with TestClient(app) as client:
            multi_ok = _build_multipart_body(
                boundary,
                files=[
                    ("images", "one.png", PNG_1X1_BYTES, "image/png"),
                    ("images", "two.jpg", JPEG_1X1_BYTES, "image/jpeg"),
                ],
            )
            multi_bad = _build_multipart_body(
                boundary,
                files=[
                    ("images", "one.png", PNG_1X1_BYTES, "image/png"),
                    ("images", "two.webp", WEBP_1X1_BYTES, "image/webp"),
                ],
            )

            results = await asyncio.gather(
                client.post("/gallery", data=multi_ok, headers=headers),
                client.post("/gallery", data=multi_bad, headers=headers),
                client.post("/gallery", data=multi_ok, headers=headers),
            )
            assert results[0].status_code == 200
            assert results[0].json() == {
                "filenames": ["one.png", "two.jpg"],
                "sizes": [len(PNG_1X1_BYTES), len(JPEG_1X1_BYTES)],
            }
            assert results[1].status_code == 422
            assert "images.1" in results[1].json()["errors"]
            assert results[2].status_code == 200

            # Single-file upload against wildcard `images.*` must pass and yield a 1-item list
            single_ok = _build_multipart_body(
                boundary,
                files=[("images", "solo.png", PNG_1X1_BYTES, "image/png")],
            )
            res_single = await client.post("/gallery", data=single_ok, headers=headers)
            assert res_single.status_code == 200
            assert res_single.json() == {
                "filenames": ["solo.png"],
                "sizes": [len(PNG_1X1_BYTES)],
            }


@pytest.mark.asyncio
async def test_security_hardening_wildcards_executables_headers_svg_padding_and_symlink() -> None:
    # 1. Wildcard mimetypes (application/*, */*) MUST NOT bypass magic-byte checks for known binary types
    async with open_upload(b"<script>alert(1)</script>", "payload", "application/pdf") as fake_pdf:
        assert (await validate({"f": fake_pdf}, {"f": "mimetypes:application/*"})).fails()
        assert (await validate({"f": fake_pdf}, {"f": "mimetypes:*/*"})).fails()

    async with open_upload(b"random garbage bytes", "payload.dat", "application/zip") as fake_zip:
        assert (await validate({"f": fake_zip}, {"f": "mimetypes:application/*"})).fails()

    async with open_upload(b"\x01\x02\x03\x04", "blob", "application/octet-stream") as raw_bin:
        assert (await validate({"f": raw_bin}, {"f": "mimetypes:application/*"})).fails()
        assert (await validate({"f": raw_bin}, {"f": "mimetypes:application/octet-stream"})).passes()

    # 2. Cross-format executable spoofing rejected (ELF cannot pass mimes:exe / PE MIME)
    async with open_upload(ELF_BYTES, "tool.exe", "application/octet-stream") as elf_as_exe:
        assert (await validate({"f": elf_as_exe}, {"f": "mimes:exe"})).fails()
        assert (await validate({"f": elf_as_exe}, {"f": "mimetypes:application/x-msdownload"})).fails()

    async with open_upload(EXE_MZ_BYTES, "tool.exe", "application/octet-stream") as real_exe:
        assert (await validate({"f": real_exe}, {"f": "mimes:exe"})).passes()
        assert (await validate({"f": real_exe}, {"f": "mimetypes:application/x-msdownload"})).passes()

    async with open_upload(ELF_BYTES, "tool.elf", "application/octet-stream") as real_elf:
        assert (await validate({"f": real_elf}, {"f": "mimes:elf"})).passes()
        assert (await validate({"f": real_elf}, {"f": "mimetypes:application/x-executable"})).passes()

    # 3. Tightened JPEG/GIF/WebP/PNG container header checks enforced across ImageRule, MimesRule, AND MimeTypesRule
    bad_containers = [
        (b"\xff\xd8\xff\xe0", "stub.jpg", "image/jpeg", "jpg"),
        (b"\xff\xd8\xff\xe0\x00\x01xx", "bad_len.jpg", "image/jpeg", "jpg"),
        (b"\xff\xd8\xff\xe0\x00\x04abXXXX", "bad_next.jpg", "image/jpeg", "jpg"),
        (b"GIF89a\x01\x00\x01\x00\x00\x00\x00;", "empty_trailer.gif", "image/gif", "gif"),
        (b"RIFF\x18\x00\x00\x00WEBPVP8 \x00\x00\x00\x00xxxx", "zero_vp8.webp", "image/webp", "webp"),
        (b"RIFF\x18\x00\x00\x00WEBPVP8L\x08\x00\x00\x00\x00xxxx", "bad_vp8l.webp", "image/webp", "webp"),
        (b"\x89PNG\r\n\x1a\n", "trunc.png", "image/png", "png"),
    ]
    for raw, fname, mime, short in bad_containers:
        async with open_upload(raw, fname, mime) as bad_f:
            assert (await validate({"f": bad_f}, {"f": "image"})).fails(), fname
            assert (await validate({"f": bad_f}, {"f": f"mimes:{short}"})).fails(), fname
            assert (await validate({"f": bad_f}, {"f": f"mimetypes:{mime}"})).fails(), fname

    # 4. >4 KiB padded comment/whitespace SVG smuggling rejected under mimes:xml and mimetypes:application/xml
    padded_comment_svg = b"<!-- " + b"A" * 5000 + b" --><svg xmlns='http://www.w3.org/2000/svg'/>"
    padded_space_svg = b" " * 5000 + b"<svg xmlns='http://www.w3.org/2000/svg'/>"
    for payload in (padded_comment_svg, padded_space_svg):
        async with open_upload(payload, "doc.xml", "application/xml") as sneaky_xml:
            assert (await validate({"f": sneaky_xml}, {"f": "mimes:xml"})).fails()
            assert (await validate({"f": sneaky_xml}, {"f": "mimetypes:application/xml"})).fails()

    # 5. UploadedFile.save(existing_dir) rejects symlink targets inside the directory
    with tempfile.TemporaryDirectory() as tmp_dir:
        base = Path(tmp_dir)
        victim = base / "victim.txt"
        victim.write_text("keep", encoding="utf-8")
        link = base / "avatar.png"
        link.symlink_to(victim)
        async with open_upload(PNG_1X1_BYTES, "avatar.png", "image/png") as up:
            with pytest.raises(PathTraversalError, match="symlink"):
                await up.save(base)
        assert victim.read_text(encoding="utf-8") == "keep"


@pytest.mark.asyncio
async def test_workflow_fixes_short_circuit_real_size_csv_memoization_and_query_shadowing(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    # 1. Failed FileRule short-circuits subsequent file & size rules (no misleading scalar min error)
    res_short = await validate(
        {"image": "abc"},
        {"image": "file|image|mimes:png|min:10"},
    )
    assert res_short.fails()
    assert res_short.errors["image"] == ["The image field must be a valid uploaded file."]

    # 2. Size validation uses actual stream length even when UploadedFile(size=0)
    async with open_upload(b"X" * 2048, "manual.txt", "text/plain", size=0) as zero_declared:
        assert (await validate({"f": zero_declared}, {"f": "min:1KB|max:4KB"})).passes()

    # 3. 0-byte extensionless text file passes mimes:txt when Content-Type is text/plain
    async with open_upload(b"", "README", "text/plain") as empty_txt:
        assert (await validate({"f": empty_txt}, {"f": "mimes:txt"})).passes()

    # 4. Windows CSV (application/vnd.ms-excel) passes mimes:csv, while real OLE2 .xls renamed .csv fails
    async with open_upload(b"id,name\n1,Ada\n", "export.csv", "application/vnd.ms-excel") as win_csv:
        assert (await validate({"f": win_csv}, {"f": "mimes:csv"})).passes()
    ole2_xls = b"\xd0\xcf\x11\xe0\xa1\xb1\x1a\xe1" + b"\x00" * 32
    async with open_upload(ole2_xls, "fake.csv", "application/vnd.ms-excel") as fake_csv:
        assert (await validate({"f": fake_csv}, {"f": "mimes:csv"})).fails()

    # 5. Per-Validator memoization: image|mimes:png|min:1B|max:2048 peeks once and measures real size once
    peek_calls = 0
    size_calls = 0
    orig_peek = UploadedFile.peek
    orig_size = UploadedFile.get_real_size

    async def _spy_peek(self: UploadedFile, size: int = 512) -> bytes:
        nonlocal peek_calls
        peek_calls += 1
        return await orig_peek(self, size)

    async def _spy_size(self: UploadedFile) -> int:
        nonlocal size_calls
        size_calls += 1
        return await orig_size(self)

    monkeypatch.setattr(UploadedFile, "peek", _spy_peek)
    monkeypatch.setattr(UploadedFile, "get_real_size", _spy_size)

    async with open_upload(PNG_1X1_BYTES, "cached.png", "image/png") as cached_png:
        res_memo = await validate(
            {"image": cached_png},
            {"image": "file|image|mimes:jpg,png|mimetypes:image/png|min:1B|max:2048"},
        )
        assert res_memo.passes()
    assert peek_calls == 1
    assert size_calls == 1

    # 6. Handler injecting BOTH Request and FormRequest clears empty file fields from query params
    class OptionalAvatarForm(FormRequest):
        def rules(self) -> dict[str, Any]:
            return {"image": "nullable|image"}

    with tempfile.TemporaryDirectory() as storage_root:
        app = _create_upload_app(storage_root)

        @app.post("/combo")
        async def combo(request: Request, form: OptionalAvatarForm) -> Response:
            return json_response(
                {
                    "req_has_image": request.has("image"),
                    "form_image": form.validated().image,
                }
            )

        boundary = "----ComboBound"
        headers = {"content-type": f"multipart/form-data; boundary={boundary}"}
        empty_body = _build_multipart_body(
            boundary,
            files=[("image", "", b"", "application/octet-stream")],
        )
        async with TestClient(app) as client:
            res_combo = await client.post("/combo?image=spoof", data=empty_body, headers=headers)
            assert res_combo.status_code == 200
            assert res_combo.json() == {"req_has_image": False, "form_image": None}
