from __future__ import annotations

import asyncio
import re
import zipfile
import zlib
from collections.abc import Generator, Mapping
from contextlib import contextmanager
from contextvars import ContextVar
from dataclasses import dataclass, field
from typing import TYPE_CHECKING, Any

from swiftpy.filesystem.exceptions import (
    FileTooLargeError,
    FileValidationError,
    InvalidFileExtensionError,
    InvalidMimeTypeError,
)

if TYPE_CHECKING:
    from swiftpy.filesystem.uploads.uploaded_file import UploadedFile

_SIZE_PATTERN = re.compile(r"^(\d+(?:\.\d+)?)\s*([a-zA-Z]+)?$")

_SIZE_MULTIPLIERS = {
    "b": 1,
    "bytes": 1,
    "k": 1024,
    "kb": 1024,
    "kib": 1024,
    "m": 1024 * 1024,
    "mb": 1024 * 1024,
    "mib": 1024 * 1024,
    "g": 1024 * 1024 * 1024,
    "gb": 1024 * 1024 * 1024,
    "gib": 1024 * 1024 * 1024,
}

_OOXML_ZIP_MIMES: tuple[str, ...] = (
    "application/vnd.openxmlformats-officedocument.wordprocessingml.document",
    "application/vnd.openxmlformats-officedocument.spreadsheetml.sheet",
    "application/vnd.openxmlformats-officedocument.presentationml.presentation",
)

_ZIP_SIGNATURES: list[bytes] = [b"PK\x03\x04", b"PK\x05\x06", b"PK\x07\x08"]
_OLE2_SIGNATURES: list[bytes] = [b"\xd0\xcf\x11\xe0\xa1\xb1\x1a\xe1"]

MAGIC_BYTE_SIGNATURES: dict[str, list[bytes]] = {
    "image/jpeg": [b"\xff\xd8\xff"],
    "image/jpg": [b"\xff\xd8\xff"],
    "image/pjpeg": [b"\xff\xd8\xff"],
    "image/png": [b"\x89PNG\r\n\x1a\n"],
    "image/x-png": [b"\x89PNG\r\n\x1a\n"],
    "image/gif": [b"GIF87a", b"GIF89a"],
    "image/tiff": [b"II*\x00", b"MM\x00*"],
    "image/x-tiff": [b"II*\x00", b"MM\x00*"],
    "application/pdf": [b"%PDF-"],
    "application/x-pdf": [b"%PDF-"],
    "application/zip": _ZIP_SIGNATURES,
    "application/x-zip-compressed": _ZIP_SIGNATURES,
    "application/vnd.openxmlformats-officedocument.wordprocessingml.document": _ZIP_SIGNATURES,
    "application/vnd.openxmlformats-officedocument.spreadsheetml.sheet": _ZIP_SIGNATURES,
    "application/vnd.openxmlformats-officedocument.presentationml.presentation": _ZIP_SIGNATURES,
    "application/msword": _OLE2_SIGNATURES,
    "application/vnd.ms-excel": _OLE2_SIGNATURES,
    "application/vnd.ms-powerpoint": _OLE2_SIGNATURES,
    "application/rtf": [b"{\\rtf"],
    "text/rtf": [b"{\\rtf"],
    "application/gzip": [b"\x1f\x8b\x08"],
    "application/x-gzip": [b"\x1f\x8b\x08"],
    "application/vnd.rar": [b"Rar!\x1a\x07\x00", b"Rar!\x1a\x07\x01\x00"],
    "application/x-rar-compressed": [b"Rar!\x1a\x07\x00", b"Rar!\x1a\x07\x01\x00"],
    "application/x-7z-compressed": [b"7z\xbc\xaf\x27\x1c"],
    "audio/ogg": [b"OggS"],
    "application/ogg": [b"OggS"],
    "video/ogg": [b"OggS"],
    "audio/flac": [b"fLaC"],
    "audio/x-flac": [b"fLaC"],
    "video/webm": [b"\x1a\x45\xdf\xa3"],
    "video/x-matroska": [b"\x1a\x45\xdf\xa3"],
    "application/vnd.sqlite3": [b"SQLite format 3\x00"],
    "application/x-sqlite3": [b"SQLite format 3\x00"],
    "application/wasm": [b"\x00asm"],
}

_MIME_ALIASES: dict[str, str] = {
    "image/jpg": "image/jpeg",
    "image/pjpeg": "image/jpeg",
    "image/x-png": "image/png",
    "image/x-ms-bmp": "image/bmp",
    "image/x-tiff": "image/tiff",
    "image/vnd.microsoft.icon": "image/x-icon",
    "image/ico": "image/x-icon",
    "application/ico": "image/x-icon",
    "application/x-zip-compressed": "application/zip",
    "application/x-zip": "application/zip",
    "application/x-pdf": "application/pdf",
    "application/x-gzip": "application/gzip",
    "application/x-rar-compressed": "application/vnd.rar",
    "audio/x-wav": "audio/wav",
    "audio/x-flac": "audio/flac",
    "audio/mp3": "audio/mpeg",
    "audio/x-mpeg": "audio/mpeg",
    "audio/x-m4a": "audio/mp4",
    "video/avi": "video/x-msvideo",
    "video/msvideo": "video/x-msvideo",
    "text/json": "application/json",
    "text/yaml": "application/yaml",
    "application/x-yaml": "application/yaml",
    "text/x-yaml": "application/yaml",
    "text/xml": "application/xml",
    "text/javascript": "application/javascript",
    "application/csv": "text/csv",
    "text/rtf": "application/rtf",
    "application/x-sqlite3": "application/vnd.sqlite3",
    "application/x-dosexec": "application/x-msdownload",
    "application/vnd.microsoft.portable-executable": "application/x-msdownload",
}

_EXTENSION_MIME_MAP: dict[str, tuple[str, ...]] = {
    "jpg": ("image/jpeg", "image/jpg"),
    "jpeg": ("image/jpeg", "image/jpg"),
    "jpe": ("image/jpeg", "image/jpg"),
    "jfif": ("image/jpeg", "image/jpg"),
    "png": ("image/png",),
    "gif": ("image/gif",),
    "webp": ("image/webp",),
    "bmp": ("image/bmp", "image/x-ms-bmp"),
    "ico": ("image/x-icon", "image/vnd.microsoft.icon"),
    "tif": ("image/tiff",),
    "tiff": ("image/tiff",),
    "avif": ("image/avif",),
    "heic": ("image/heic",),
    "heif": ("image/heif",),
    "svg": ("image/svg+xml",),
    "pdf": ("application/pdf",),
    "zip": ("application/zip", "application/x-zip-compressed"),
    "gz": ("application/gzip", "application/x-gzip"),
    "rar": ("application/vnd.rar", "application/x-rar-compressed"),
    "7z": ("application/x-7z-compressed",),
    "doc": ("application/msword",),
    "xls": ("application/vnd.ms-excel",),
    "ppt": ("application/vnd.ms-powerpoint",),
    "docx": ("application/vnd.openxmlformats-officedocument.wordprocessingml.document",),
    "xlsx": ("application/vnd.openxmlformats-officedocument.spreadsheetml.sheet",),
    "pptx": ("application/vnd.openxmlformats-officedocument.presentationml.presentation",),
    "rtf": ("application/rtf", "text/rtf"),
    "mp3": ("audio/mpeg",),
    "wav": ("audio/wav", "audio/x-wav"),
    "ogg": ("audio/ogg", "application/ogg", "video/ogg"),
    "flac": ("audio/flac", "audio/x-flac"),
    "m4a": ("audio/mp4",),
    "mp4": ("video/mp4",),
    "mov": ("video/quicktime",),
    "webm": ("video/webm",),
    "mkv": ("video/x-matroska",),
    "avi": ("video/x-msvideo",),
    "sqlite": ("application/vnd.sqlite3", "application/x-sqlite3"),
    "db": ("application/vnd.sqlite3", "application/x-sqlite3"),
    "wasm": ("application/wasm",),
    "txt": ("text/plain",),
    "csv": ("text/csv", "application/csv"),
    "tsv": ("text/tab-separated-values",),
    "json": ("application/json", "text/json"),
    "md": ("text/markdown",),
    "markdown": ("text/markdown",),
    "yaml": ("application/yaml", "text/yaml", "application/x-yaml", "text/x-yaml"),
    "yml": ("application/yaml", "text/yaml", "application/x-yaml", "text/x-yaml"),
    "xml": ("application/xml", "text/xml"),
    "html": ("text/html",),
    "htm": ("text/html",),
    "css": ("text/css",),
    "js": ("application/javascript", "text/javascript"),
    "mjs": ("application/javascript", "text/javascript"),
}

_TEXT_EXTENSIONS: frozenset[str] = frozenset(
    {
        "txt",
        "csv",
        "tsv",
        "json",
        "md",
        "markdown",
        "yaml",
        "yml",
        "xml",
        "html",
        "htm",
        "css",
        "js",
        "mjs",
    }
)

_TEXT_PLAIN_COMPATIBLE_EXTENSIONS: frozenset[str] = frozenset(
    {"txt", "csv", "tsv", "json", "md", "markdown", "yaml", "yml"}
)

_RASTER_IMAGE_MIMES: frozenset[str] = frozenset(
    {
        "image/jpeg",
        "image/png",
        "image/gif",
        "image/webp",
        "image/bmp",
        "image/x-icon",
        "image/tiff",
        "image/avif",
        "image/heic",
        "image/heif",
    }
)

_SPECIAL_MAGIC_MIMES: frozenset[str] = frozenset(
    {
        "image/webp",
        "image/bmp",
        "image/x-icon",
        "image/avif",
        "image/heic",
        "image/heif",
        "audio/mpeg",
        "audio/wav",
        "audio/mp4",
        "video/mp4",
        "video/quicktime",
        "video/x-msvideo",
    }
)

_EXECUTABLE_MIMES: frozenset[str] = frozenset(
    {
        "application/x-msdownload",
        "application/x-dosexec",
        "application/x-executable",
        "application/x-mach-binary",
        "application/vnd.microsoft.portable-executable",
    }
)

_EXECUTABLE_EXTENSIONS: frozenset[str] = frozenset({"exe", "dll", "com", "scr", "so", "elf"})

_BINARY_BINARY_EXTS: frozenset[str] = frozenset(
    {
        "jpg",
        "jpeg",
        "jpe",
        "jfif",
        "png",
        "gif",
        "webp",
        "bmp",
        "ico",
        "tif",
        "tiff",
        "avif",
        "heic",
        "heif",
        "pdf",
        "zip",
        "gz",
        "rar",
        "7z",
        "doc",
        "xls",
        "ppt",
        "docx",
        "xlsx",
        "pptx",
        "rtf",
        "mp3",
        "wav",
        "ogg",
        "flac",
        "m4a",
        "mp4",
        "mov",
        "webm",
        "mkv",
        "avi",
        "sqlite",
        "db",
        "wasm",
    }
)

_SVG_ROOT_RE = re.compile(r"^<svg(?:\s|>|/)", re.IGNORECASE)
_SVG_PREFIX_DECL_RE = re.compile(r"^(?:<\?xml\b[^>]*\?>|<!doctype\s+svg\b[^>]*>)", re.IGNORECASE)


def _build_mime_extension_map() -> dict[str, tuple[str, ...]]:
    mapping: dict[str, list[str]] = {}
    for ext, mimes in _EXTENSION_MIME_MAP.items():
        for raw_mime in mimes:
            norm = _MIME_ALIASES.get(raw_mime, raw_mime)
            mapping.setdefault(norm, [])
            if ext not in mapping[norm]:
                mapping[norm].append(ext)
            if raw_mime != norm:
                mapping.setdefault(raw_mime, [])
                if ext not in mapping[raw_mime]:
                    mapping[raw_mime].append(ext)
    return {k: tuple(v) for k, v in mapping.items()}


_MIME_EXTENSION_MAP: dict[str, tuple[str, ...]] = _build_mime_extension_map()


def normalize_mime(mime: str) -> str:
    """Strip parameters, lowercase, and canonicalize common MIME aliases."""
    clean = mime.split(";", 1)[0].strip().lower()
    return _MIME_ALIASES.get(clean, clean)


def is_size_with_unit(value: str) -> bool:
    """Return True if `value` is a numeric size paired with a supported unit (e.g. '2MB', '500KB')."""
    match = _SIZE_PATTERN.match(value.strip())
    if not match or not match.group(2):
        return False
    return match.group(2).lower() in _SIZE_MULTIPLIERS


def parse_size_to_bytes(size: int | str) -> int:
    """Parse integer or string size (e.g. '5MB', '500KB') into integer bytes."""
    if isinstance(size, int) and not isinstance(size, bool):
        return size
    if not isinstance(size, str):
        raise TypeError(f"Invalid size value: {size!r}")
    match = _SIZE_PATTERN.match(size.strip())
    if not match:
        raise ValueError(f"Invalid size string: '{size}'")
    value = float(match.group(1))
    unit = (match.group(2) or "b").lower()
    mult = _SIZE_MULTIPLIERS.get(unit)
    if mult is None:
        raise ValueError(f"Unsupported size unit: '{unit}' in '{size}'")
    return int(value * mult)


def _is_bmp_header(header: bytes) -> bool:
    if (
        len(header) < 18
        or header[:2] != b"BM"
        or header[6:10] != b"\x00\x00\x00\x00"
    ):
        return False
    pixel_offset = int.from_bytes(header[10:14], "little")
    dib_size = int.from_bytes(header[14:18], "little")
    return pixel_offset >= 14 and dib_size in {12, 40, 52, 56, 64, 108, 124}


def _is_ico_header(header: bytes) -> bool:
    return (
        len(header) >= 6
        and header[:4] == b"\x00\x00\x01\x00"
        and int.from_bytes(header[4:6], "little") >= 1
    )


def has_valid_image_container_header(header: bytes, mime: str) -> bool:
    """
    Verify bounded container-level header structure for detected image MIME types.
    This checks leading header metadata only (e.g. PNG IHDR + CRC, WebP RIFF+VP8,
    GIF LSD + trailing block presence, JPEG marker byte) and is NOT full image decoding.
    """
    canon = normalize_mime(mime)
    if canon == "image/png":
        if len(header) < 33 or not header.startswith(b"\x89PNG\r\n\x1a\n"):
            return False
        ihdr_len = int.from_bytes(header[8:12], "big")
        if ihdr_len != 13 or header[12:16] != b"IHDR":
            return False
        width = int.from_bytes(header[16:20], "big")
        height = int.from_bytes(header[20:24], "big")
        if width == 0 or height == 0:
            return False
        expected_crc = int.from_bytes(header[29:33], "big")
        actual_crc = zlib.crc32(header[12:29]) & 0xFFFFFFFF
        return actual_crc == expected_crc
    if canon == "image/webp":
        if len(header) < 20 or header[:4] != b"RIFF" or header[8:12] != b"WEBP":
            return False
        riff_size = int.from_bytes(header[4:8], "little")
        if riff_size < 12:
            return False
        chunk_tag = header[12:16]
        chunk_size = int.from_bytes(header[16:20], "little")
        if chunk_tag == b"VP8 ":
            return chunk_size >= 10
        if chunk_tag == b"VP8L":
            return chunk_size >= 5 and (len(header) < 21 or header[20] == 0x2F)
        if chunk_tag == b"VP8X":
            return chunk_size == 10 and len(header) >= 30
        return False
    if canon == "image/gif":
        if len(header) < 14 or header[:6] not in {b"GIF87a", b"GIF89a"}:
            return False
        width = int.from_bytes(header[6:8], "little")
        height = int.from_bytes(header[8:10], "little")
        if width == 0 or height == 0:
            return False
        has_gct = (header[10] & 0x80) != 0
        if not has_gct:
            return header[13] in {0x2C, 0x21}
        gct_bytes = 3 * (1 << ((header[10] & 0x07) + 1))
        next_block_offset = 13 + gct_bytes
        if next_block_offset < len(header):
            return header[next_block_offset] in {0x2C, 0x21}
        return len(header) >= 512
    if canon == "image/jpeg":
        if len(header) < 6 or header[:3] != b"\xff\xd8\xff":
            return False
        marker = header[3]
        if not (0xC0 <= marker <= 0xFE):
            return False
        if marker in {0xD0, 0xD1, 0xD2, 0xD3, 0xD4, 0xD5, 0xD6, 0xD7, 0xD8, 0xD9}:
            return False
        seg_len = int.from_bytes(header[4:6], "big")
        if seg_len < 2:
            return False
        next_marker_pos = 4 + seg_len
        if next_marker_pos < len(header):
            return header[next_marker_pos] == 0xFF
        return True
    if canon == "image/bmp":
        return _is_bmp_header(header)
    if canon == "image/x-icon":
        return _is_ico_header(header)
    if canon == "image/tiff":
        return len(header) >= 8 and header[:4] in {b"II*\x00", b"MM\x00*"}
    if canon in {"image/avif", "image/heic", "image/heif"}:
        return len(header) >= 12 and canon in detect_mime_from_bytes(header)
    return False


_OOXML_REQUIRED_PREFIXES: dict[str, str] = {
    "docx": "word/",
    "xlsx": "xl/",
    "pptx": "ppt/",
}
_MAX_OOXML_ZIP_ENTRIES: int = 2048


def _inspect_ooxml_sync(file_obj: Any, expected_ext: str) -> bool:
    """Verify bounded ZIP central-directory markers for OOXML documents without decompressing entries."""
    prefix = _OOXML_REQUIRED_PREFIXES.get(expected_ext)
    if prefix is None:
        return False
    try:
        file_obj.seek(0)
        with zipfile.ZipFile(file_obj, mode="r") as zf:
            infos = zf.infolist()
            if len(infos) > _MAX_OOXML_ZIP_ENTRIES:
                return False
            has_content_types = False
            has_part_dir = False
            for info in infos:
                name = info.filename
                if name == "[Content_Types].xml":
                    has_content_types = True
                elif name.startswith(prefix):
                    has_part_dir = True
                if has_content_types and has_part_dir:
                    return True
            return False
    except (zipfile.BadZipFile, OSError, ValueError, RuntimeError):
        return False
    finally:
        try:
            file_obj.seek(0)
        except (OSError, ValueError):
            pass


@dataclass(slots=True)
class _FileInspectionCache:
    inspections: dict[tuple[int, int], FileInspection | None] = field(default_factory=dict)
    sizes: dict[int, tuple[int, int] | None] = field(default_factory=dict)
    ooxml: dict[tuple[int, str], bool] = field(default_factory=dict)
    refs: list[Any] = field(default_factory=list)


_ACTIVE_FILE_INSPECTION_CACHE: ContextVar[_FileInspectionCache | None] = ContextVar(
    "_swiftpy_file_inspection_cache",
    default=None,
)


@contextmanager
def file_inspection_scope() -> Generator[None, None, None]:
    """Scope per-validation UploadedFile inspection/size memoization with guaranteed cleanup."""
    token = _ACTIVE_FILE_INSPECTION_CACHE.set(_FileInspectionCache())
    try:
        yield
    finally:
        _ACTIVE_FILE_INSPECTION_CACHE.reset(token)


async def verify_ooxml_archive(uploaded: UploadedFile, ext: str) -> bool:
    """Verify that a ZIP-backed UploadedFile contains valid OOXML markers for `ext` (`docx`/`xlsx`/`pptx`)."""
    if getattr(type(uploaded), "_is_swiftpy_uploaded_file", False) is not True:
        return False
    if uploaded.is_closed:
        return False
    clean_ext = ext.strip().lstrip(".").lower()
    if clean_ext not in _OOXML_REQUIRED_PREFIXES:
        return False
    cache = _ACTIVE_FILE_INSPECTION_CACHE.get()
    cache_key = (id(uploaded), clean_ext)
    if cache is not None and cache_key in cache.ooxml:
        return cache.ooxml[cache_key]
    result = await asyncio.to_thread(_inspect_ooxml_sync, uploaded._file, clean_ext)
    if cache is not None:
        cache.refs.append(uploaded)
        cache.ooxml[cache_key] = result
    return result


@dataclass(frozen=True, slots=True)
class FileInspection:
    """Centralized bounded inspection snapshot for an UploadedFile."""

    header: bytes
    extension: str
    declared_mime: str
    detected_mimes: tuple[str, ...]
    is_svg: bool
    is_executable: bool
    is_valid_text: bool
    executable_mime: str | None = None
    has_ambiguous_xml_prolog: bool = False


async def inspect_uploaded_file(
    uploaded: UploadedFile,
    *,
    header_bytes: int = 4096,
) -> FileInspection | None:
    """
    Safely peek bounded leading bytes from an UploadedFile (restoring cursor to 0)
    and return a centralized MIME/signature/text inspection result, or None if
    unreadable/closed/non-seekable.
    """
    if getattr(type(uploaded), "_is_swiftpy_uploaded_file", False) is not True:
        return None
    if uploaded.is_closed:
        return None
    cache = _ACTIVE_FILE_INSPECTION_CACHE.get()
    cache_key = (id(uploaded), header_bytes)
    if cache is not None and cache_key in cache.inspections:
        return cache.inspections[cache_key]
    try:
        header = await uploaded.peek(header_bytes)
    except (OSError, ValueError):
        if cache is not None:
            cache.refs.append(uploaded)
            cache.inspections[cache_key] = None
        return None
    detected_mimes = detect_mime_from_bytes(header)
    result: FileInspection
    if detected_mimes:
        exec_mime = detect_executable_mime(header)
        result = FileInspection(
            header=header,
            extension=uploaded.extension.lower(),
            declared_mime=normalize_mime(uploaded.content_type),
            detected_mimes=detected_mimes,
            is_svg=False,
            is_executable=exec_mime is not None,
            is_valid_text=False,
            executable_mime=exec_mime,
            has_ambiguous_xml_prolog=False,
        )
    else:
        text_preview = _decode_text_preview(header) if header else ""
        is_valid_text = text_preview is not None
        exec_mime = _detect_executable_mime_with_text_flag(
            header, is_valid_text=is_valid_text
        )
        is_svg = False
        ambiguous_xml = False
        if header and text_preview is not None:
            is_svg, ambiguous_xml = _analyze_xml_prolog(text_preview)
        result = FileInspection(
            header=header,
            extension=uploaded.extension.lower(),
            declared_mime=normalize_mime(uploaded.content_type),
            detected_mimes=detected_mimes,
            is_svg=is_svg,
            is_executable=exec_mime is not None,
            is_valid_text=is_valid_text,
            executable_mime=exec_mime,
            has_ambiguous_xml_prolog=ambiguous_xml,
        )
    if cache is not None:
        cache.refs.append(uploaded)
        cache.inspections[cache_key] = result
    return result


async def inspect_uploaded_file_size(uploaded: UploadedFile) -> tuple[int, int] | None:
    """
    Safely retrieve `(declared_size, real_size)` from an open, seekable UploadedFile
    without consuming the stream, returning None if closed or unreadable.
    """
    if getattr(type(uploaded), "_is_swiftpy_uploaded_file", False) is not True:
        return None
    if uploaded.is_closed:
        return None
    cache = _ACTIVE_FILE_INSPECTION_CACHE.get()
    cache_key = id(uploaded)
    if cache is not None and cache_key in cache.sizes:
        return cache.sizes[cache_key]
    try:
        real_size = await uploaded.get_real_size()
    except (OSError, ValueError):
        if cache is not None:
            cache.refs.append(uploaded)
            cache.sizes[cache_key] = None
        return None
    result = (uploaded.size, real_size)
    if cache is not None:
        cache.refs.append(uploaded)
        cache.sizes[cache_key] = result
    return result


def _is_mp3_header(header: bytes) -> bool:
    if header.startswith(b"ID3"):
        return True
    if len(header) >= 2 and header[0] == 0xFF and (header[1] & 0xE0) == 0xE0:
        layer = (header[1] >> 1) & 0x03
        version = (header[1] >> 3) & 0x03
        return layer != 0 and version != 1
    return False


def _extract_ftyp_brands(header: bytes) -> set[bytes]:
    if len(header) < 12 or header[4:8] != b"ftyp":
        return set()
    brands: set[bytes] = {header[8:12]}
    limit = min(len(header), 128)
    for idx in range(16, limit - 3, 4):
        brands.add(header[idx : idx + 4])
    return brands


def _decode_text_preview(header: bytes) -> str | None:
    """Decode header bytes as UTF-8, allowing an incomplete trailing sequence on truncated peeks."""
    if b"\x00" in header:
        return None
    sample = header[3:] if header.startswith(b"\xef\xbb\xbf") else header
    try:
        text = sample.decode("utf-8", errors="strict")
    except UnicodeDecodeError as exc:
        if exc.reason == "unexpected end of data" and exc.end == len(sample):
            text = sample[: exc.start].decode("utf-8", errors="strict")
        else:
            return None
    for ch in text:
        code = ord(ch)
        if code < 32 and ch not in ("\t", "\n", "\r", "\x0b", "\x0c"):
            return None
    return text


def is_valid_text_header(header: bytes) -> bool:
    """Return True if leading bytes contain valid UTF-8 text without NUL or binary control bytes."""
    return _decode_text_preview(header) is not None


def _analyze_xml_prolog(text: str) -> tuple[bool, bool]:
    """
    Inspect leading XML prolog/comments/declarations within a bounded text preview.
    Returns `(is_svg_root, has_ambiguous_xml_prolog)`.
    """
    cursor = text.lstrip()
    if not cursor:
        return False, len(text) >= 512
    saw_prolog = False
    for _ in range(16):
        if cursor.startswith("<!--"):
            saw_prolog = True
            end_idx = cursor.find("-->")
            if end_idx == -1:
                return False, True
            cursor = cursor[end_idx + 3 :].lstrip()
            continue
        match = _SVG_PREFIX_DECL_RE.match(cursor)
        if match:
            saw_prolog = True
            cursor = cursor[match.end() :].lstrip()
            continue
        break
    if _SVG_ROOT_RE.match(cursor):
        return True, False
    if saw_prolog and (
        not cursor
        or cursor.startswith("<!--")
        or bool(_SVG_PREFIX_DECL_RE.match(cursor))
    ):
        return False, True
    return False, False


def is_svg_header(header: bytes) -> bool:
    """Return True if leading bytes start an SVG XML document."""
    if not header:
        return False
    text = _decode_text_preview(header)
    if text is None:
        return False
    is_svg, _ = _analyze_xml_prolog(text)
    return is_svg


def _detect_executable_mime_with_text_flag(
    header: bytes,
    *,
    is_valid_text: bool,
) -> str | None:
    if not header:
        return None
    if header.startswith(b"\x7fELF"):
        return "application/x-executable"
    if header.startswith(
        (
            b"\xfe\xed\xfa\xce",
            b"\xce\xfa\xed\xfe",
            b"\xfe\xed\xfa\xcf",
            b"\xcf\xfa\xed\xfe",
            b"\xca\xfe\xba\xbe",
        )
    ):
        return "application/x-mach-binary"
    if header.startswith(b"MZ") and not is_valid_text:
        return "application/x-msdownload"
    return None


def detect_executable_mime(header: bytes) -> str | None:
    """Return canonical executable MIME type for ELF, Mach-O, or binary PE/MZ headers, else None."""
    if not header:
        return None
    if header.startswith(b"\x7fELF"):
        return "application/x-executable"
    if header.startswith(
        (
            b"\xfe\xed\xfa\xce",
            b"\xce\xfa\xed\xfe",
            b"\xfe\xed\xfa\xcf",
            b"\xcf\xfa\xed\xfe",
            b"\xca\xfe\xba\xbe",
        )
    ):
        return "application/x-mach-binary"
    if header.startswith(b"MZ") and not is_valid_text_header(header):
        return "application/x-msdownload"
    return None


def is_binary_or_executable_header(header: bytes) -> bool:
    """Return True if header begins with an executable binary signature (PE/MZ, ELF, Mach-O)."""
    return detect_executable_mime(header) is not None


def detect_mime_from_bytes(header: bytes) -> tuple[str, ...]:
    """Detect canonical MIME types matching leading file magic bytes."""
    if not header:
        return ()

    if len(header) >= 12 and header[:4] == b"RIFF":
        riff_tag = header[8:12]
        if riff_tag == b"WEBP":
            return ("image/webp",)
        if riff_tag == b"WAVE":
            return ("audio/wav",)
        if riff_tag == b"AVI ":
            return ("video/x-msvideo",)

    if _is_bmp_header(header):
        return ("image/bmp",)
    if _is_ico_header(header):
        return ("image/x-icon",)

    brands = _extract_ftyp_brands(header)
    if brands:
        matched_bmff: list[str] = []
        if b"avif" in brands or b"avis" in brands:
            matched_bmff.append("image/avif")
        if (brands & {b"heic", b"heix", b"hevc", b"hevx"}) or (
            (brands & {b"mif1", b"msf1"}) and "image/avif" not in matched_bmff
        ):
            matched_bmff.extend(("image/heic", "image/heif"))
        if b"qt  " in brands:
            matched_bmff.append("video/quicktime")
        if brands & {b"M4A ", b"M4B ", b"M4P "}:
            matched_bmff.append("audio/mp4")
        if brands & {b"isom", b"iso2", b"mp41", b"mp42", b"avc1", b"M4V ", b"dash"}:
            matched_bmff.append("video/mp4")
        if matched_bmff:
            return tuple(dict.fromkeys(matched_bmff))

    if header.startswith(b"\x1a\x45\xdf\xa3"):
        lowered_head = header[:64].lower()
        if b"webm" in lowered_head:
            return ("video/webm",)
        if b"matroska" in lowered_head:
            return ("video/x-matroska",)
        return ("video/webm", "video/x-matroska")

    if _is_mp3_header(header):
        return ("audio/mpeg",)

    matched: list[str] = []
    for raw_mime, signatures in MAGIC_BYTE_SIGNATURES.items():
        if raw_mime in _OOXML_ZIP_MIMES:
            continue
        if any(header.startswith(sig) for sig in signatures):
            canon = normalize_mime(raw_mime)
            if canon not in matched:
                matched.append(canon)
    return tuple(matched)


def has_magic_signature(mime: str) -> bool:
    """Return True if canonical MIME type requires binary magic-byte verification."""
    canon = normalize_mime(mime)
    return canon in MAGIC_BYTE_SIGNATURES or canon in _SPECIAL_MAGIC_MIMES


def mimes_for_extension(ext: str) -> tuple[str, ...]:
    """Return known MIME types for a file extension (case-insensitive, leading dot ignored)."""
    clean = ext.strip().lstrip(".").lower()
    return _EXTENSION_MIME_MAP.get(clean, ())


def container_mimes_for_extension(ext: str) -> tuple[str, ...]:
    """Return underlying binary container MIME types for extensions sharing a container (e.g. docx -> zip)."""
    clean = ext.strip().lstrip(".").lower()
    if clean in {"docx", "xlsx", "pptx"}:
        return ("application/zip",)
    return tuple(dict.fromkeys(normalize_mime(m) for m in mimes_for_extension(clean)))


def extensions_for_mime(mime: str) -> tuple[str, ...]:
    """Return known extensions associated with a MIME type."""
    canon = normalize_mime(mime)
    return _MIME_EXTENSION_MAP.get(canon, _MIME_EXTENSION_MAP.get(mime.strip().lower(), ()))


def is_text_extension(ext: str) -> bool:
    """Return True if extension identifies a known plain/structured text format."""
    return ext.strip().lstrip(".").lower() in _TEXT_EXTENSIONS


def is_binary_extension(ext: str) -> bool:
    """Return True if extension identifies a known binary format with magic-byte enforcement."""
    return ext.strip().lstrip(".").lower() in _BINARY_BINARY_EXTS


def is_text_plain_compatible_extension(ext: str) -> bool:
    """Return True if `text/plain` is an acceptable declared MIME for `ext`."""
    return ext.strip().lstrip(".").lower() in _TEXT_PLAIN_COMPATIBLE_EXTENSIONS


def is_image_mime(mime: str, *, allow_svg: bool = False) -> bool:
    """Return True if `mime` is a supported image MIME type."""
    canon = normalize_mime(mime)
    if canon in _RASTER_IMAGE_MIMES:
        return True
    return allow_svg and canon == "image/svg+xml"


def is_executable_mime(mime: str) -> bool:
    """Return True if `mime` identifies a native binary executable format."""
    return normalize_mime(mime) in _EXECUTABLE_MIMES


def is_executable_extension(ext: str) -> bool:
    """Return True if `ext` identifies a native binary executable extension."""
    return ext.strip().lstrip(".").lower() in _EXECUTABLE_EXTENSIONS


def verify_magic_bytes(header: bytes, expected_mime: str) -> bool:
    """
    Verify if header bytes match known magic signatures for expected_mime.
    Fails closed (returns False) when expected_mime has no known signature.
    """
    mime = expected_mime.split(";", 1)[0].strip().lower()
    if not header:
        return False

    canon = normalize_mime(mime)
    if canon == "image/webp":
        return len(header) >= 12 and header.startswith(b"RIFF") and header[8:12] == b"WEBP"
    if canon == "image/bmp":
        return _is_bmp_header(header)
    if canon == "image/x-icon":
        return _is_ico_header(header)
    if canon == "audio/mpeg":
        return _is_mp3_header(header)
    if canon == "audio/wav":
        return len(header) >= 12 and header.startswith(b"RIFF") and header[8:12] == b"WAVE"
    if canon == "video/x-msvideo":
        return len(header) >= 12 and header.startswith(b"RIFF") and header[8:12] == b"AVI "
    if canon in {"image/avif", "image/heic", "image/heif", "audio/mp4", "video/mp4", "video/quicktime"}:
        return canon in detect_mime_from_bytes(header)

    signatures = MAGIC_BYTE_SIGNATURES.get(mime) or MAGIC_BYTE_SIGNATURES.get(canon)
    if not signatures:
        return False

    return any(header.startswith(sig) for sig in signatures)


class FileValidator:
    """Upload validation engine enforcing size, extension, MIME, and magic byte constraints."""

    def __init__(self, rules: Mapping[str, Any]) -> None:
        if not isinstance(rules, Mapping):
            raise TypeError(
                f"FileValidator rules must be a mapping, got {type(rules).__name__}."
            )
        self.rules: dict[str, Any] = dict(rules)

    def _resolve_magic_byte_candidates(
        self,
        file: UploadedFile,
        allowed_extensions: list[str] | None,
        allowed_mimes: list[str] | None,
    ) -> list[str]:
        """Resolve authoritative MIME signature candidates derived from server policy."""
        file_ext = file.extension.lower()
        declared_mime = file.content_type.split(";", 1)[0].strip().lower()
        ext_mimes = list(_EXTENSION_MIME_MAP.get(file_ext, ()))

        if allowed_extensions is not None and allowed_mimes is not None:
            if not ext_mimes:
                return []
            return [m for m in ext_mimes if m in allowed_mimes]

        if allowed_extensions is not None:
            return ext_mimes

        if allowed_mimes is not None:
            if ext_mimes:
                return [m for m in ext_mimes if m in allowed_mimes]
            return allowed_mimes

        if ext_mimes:
            return ext_mimes
        return [declared_mime]

    async def validate(self, file: UploadedFile, field_name: str = "file") -> None:
        errors: list[str] = []

        # Derive actual real byte size from underlying file to prevent metadata spoofing
        real_size = await file.get_real_size()

        max_size_raw = self.rules.get("max_size")
        if max_size_raw is not None:
            max_bytes = parse_size_to_bytes(max_size_raw)
            if file.size > max_bytes or real_size > max_bytes:
                errors.append(f"The {field_name} must not be greater than {max_size_raw}.")

        min_size_raw = self.rules.get("min_size")
        if min_size_raw is not None:
            min_bytes = parse_size_to_bytes(min_size_raw)
            if file.size < min_bytes or real_size < min_bytes:
                errors.append(f"The {field_name} must not be less than {min_size_raw}.")

        extensions = self.rules.get("extensions")
        ext_list: list[str] | None = None
        if extensions is not None:
            ext_list = [str(e).lstrip(".").lower() for e in extensions]
            if file.extension.lower() not in ext_list:
                allowed_str = ", ".join(ext_list)
                errors.append(f"The {field_name} must be a file of type: {allowed_str}.")

        mimes = self.rules.get("mimes")
        mime_list: list[str] | None = None
        if mimes is not None:
            mime_list = [str(m).split(";", 1)[0].strip().lower() for m in mimes]
            declared_mime = file.content_type.split(";", 1)[0].strip().lower()
            if declared_mime not in mime_list:
                allowed_str = ", ".join(mime_list)
                errors.append(f"The {field_name} must have a MIME type of: {allowed_str}.")

        magic_bytes_check = self.rules.get("magic_bytes", False)
        if magic_bytes_check:
            await file.seek(0)
            header = await file.read(32)
            await file.seek(0)
            candidates = self._resolve_magic_byte_candidates(file, ext_list, mime_list)
            declared_mime = file.content_type.split(";", 1)[0].strip().lower()
            matched_policy = bool(candidates) and any(
                verify_magic_bytes(header, mime) for mime in candidates
            )
            if ext_list is None and mime_list is None:
                matched_policy = matched_policy and verify_magic_bytes(header, declared_mime)
            if not matched_policy:
                errors.append(
                    f"The {field_name} content does not match an expected file signature."
                )

        if errors:
            error_map = {field_name: errors}
            if any("greater than" in e for e in errors):
                raise FileTooLargeError(errors[0])
            if any("file of type" in e for e in errors):
                raise InvalidFileExtensionError(error_map, message=errors[0])
            if any("MIME type" in e for e in errors):
                raise InvalidMimeTypeError(error_map, message=errors[0])
            raise FileValidationError(errors=error_map, message=errors[0])
