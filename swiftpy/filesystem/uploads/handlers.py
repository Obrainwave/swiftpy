from __future__ import annotations

import asyncio
import posixpath
import re
import tempfile
from collections.abc import AsyncIterator, Callable
from pathlib import Path
from typing import Any
from urllib.parse import unquote

from swiftpy.filesystem.exceptions import (
    FileTooLargeError,
    MalformedMultipartError,
)
from swiftpy.filesystem.uploads.uploaded_file import UploadedFile
from swiftpy.http.exceptions import ClientDisconnect

_HEADER_SPLIT = b"\r\n\r\n"
_LINE_SPLIT = b"\r\n"
_CD_NAME_RE = re.compile(r'(?:^|;\s*)name=(?:"([^"]+)"|([^;\s]+))', re.IGNORECASE)
_CD_FILENAME_STAR_RE = re.compile(
    r'(?:^|;\s*)filename\*\s*=\s*(?:"([^"]*)"|([^;\s]+))',
    re.IGNORECASE,
)
_CD_FILENAME_RE = re.compile(
    r'(?:^|;\s*)filename\s*=\s*(?:"([^"]*)"|([^;\s]+))',
    re.IGNORECASE,
)


def _extract_cd_filename(cd: str) -> tuple[bool, str]:
    """Extract `(has_filename, raw_filename)` supporting quoted, unquoted, and RFC 5987 `filename*`."""
    star_m = _CD_FILENAME_STAR_RE.search(cd)
    if star_m is not None:
        raw_star = (star_m.group(1) if star_m.group(1) is not None else star_m.group(2)) or ""
        parts = raw_star.split("'", 2)
        if len(parts) == 3:
            charset = parts[0].strip() or "utf-8"
            try:
                decoded = unquote(parts[2], encoding=charset, errors="replace")
            except LookupError:
                decoded = unquote(parts[2], encoding="utf-8", errors="replace")
            return True, decoded
        return True, unquote(raw_star, encoding="utf-8", errors="replace")

    fname_m = _CD_FILENAME_RE.search(cd)
    if fname_m is not None:
        val = fname_m.group(1) if fname_m.group(1) is not None else (fname_m.group(2) or "")
        return True, val
    return False, ""


def _open_part_spool(
    memory_limit: int,
    temp_dir: str | None,
) -> tempfile.SpooledTemporaryFile[bytes]:
    return tempfile.SpooledTemporaryFile(max_size=memory_limit, dir=temp_dir)


def _write_and_rewind_sync(
    spool: tempfile.SpooledTemporaryFile[bytes],
    data: bytes,
) -> None:
    if data:
        spool.write(data)
    spool.seek(0)


def _sanitize_part_filename(raw_name: str) -> str:
    """Normalize slashes, extract basename, and reject dot/control-char traversal."""
    if "\x00" in raw_name or "\r" in raw_name or "\n" in raw_name:
        raise MalformedMultipartError("Invalid control character in upload filename.")
    normalized = raw_name.replace("\\", "/")
    cleaned = posixpath.basename(normalized)
    if cleaned in {"", ".", ".."}:
        raise MalformedMultipartError("Invalid traversal segment in upload filename.")
    return cleaned


class FormData:
    """Container for parsed multipart form fields and uploaded files."""

    def __init__(self) -> None:
        self.fields: dict[str, str] = {}
        self.fields_list: dict[str, list[str]] = {}
        self.files: dict[str, UploadedFile] = {}
        self.files_list: dict[str, list[UploadedFile]] = {}
        self.empty_file_fields: set[str] = set()

    def add_field(self, name: str, value: str) -> None:
        self.fields[name] = value
        self.fields_list.setdefault(name, []).append(value)

    def add_file(self, name: str, file: UploadedFile) -> None:
        self.files[name] = file
        self.files_list.setdefault(name, []).append(file)

    def add_empty_file_field(self, name: str) -> None:
        """Record an unselected multipart file input (filename="") without exposing it as text or file."""
        self.empty_file_fields.add(name)

    def get(self, name: str, default: Any = None) -> Any:
        if name in self.fields:
            return self.fields[name]
        if name in self.files:
            return self.files[name]
        return default

    def get_file(self, name: str) -> UploadedFile | None:
        return self.files.get(name)

    def get_files(self, name: str) -> list[UploadedFile]:
        return list(self.files_list.get(name, []))

    def all_files(self) -> list[UploadedFile]:
        result: list[UploadedFile] = []
        for flist in self.files_list.values():
            result.extend(flist)
        return result

    async def close(self) -> None:
        """Close and discard all spooled uploaded files."""
        files_to_close = [f for flist in self.files_list.values() for f in flist]
        try:
            for idx, f in enumerate(files_to_close):
                try:
                    await f.close()
                except OSError:
                    pass
                except BaseException:
                    for rem in files_to_close[idx:]:
                        if not rem.is_closed:
                            try:
                                rem._file.close()
                            except OSError:
                                pass
                    raise
        finally:
            self.files.clear()
            self.files_list.clear()


class MultipartParser:
    """
    Streaming multipart/form-data parser.
    Enforces bounded memory via SpooledTemporaryFile and streaming size limits.
    """

    def __init__(
        self,
        boundary: bytes,
        *,
        max_file_size: int = 100 * 1024 * 1024,
        max_request_size: int = 200 * 1024 * 1024,
        memory_limit: int = 1024 * 1024,
        max_field_size: int | None = None,
        max_part_header_size: int = 16 * 1024,
        max_parts: int = 1000,
        temp_dir: str | Path | None = None,
    ) -> None:
        self.boundary = boundary
        self.delimiter = b"--" + boundary
        self.close_delimiter = b"--" + boundary + b"--"
        self.max_file_size = max_file_size
        self.max_request_size = max_request_size
        self.memory_limit = memory_limit
        self.max_field_size = max_field_size if max_field_size is not None else memory_limit
        self.max_part_header_size = max_part_header_size
        self.max_parts = max_parts
        self.temp_dir = str(temp_dir) if temp_dir is not None else None

    @classmethod
    def extract_boundary(cls, content_type: str) -> bytes:
        match = re.search(r'boundary=(?:"([^"]+)"|([^;\s]+))', content_type, re.IGNORECASE)
        if not match:
            raise MalformedMultipartError("Missing or invalid multipart boundary in Content-Type header.")
        boundary_str = match.group(1) or match.group(2)
        return boundary_str.encode("latin-1")

    async def parse(
        self,
        stream: AsyncIterator[bytes] | Callable[[], Any],
    ) -> FormData:
        form_data = FormData()
        buffer = bytearray()
        total_request_bytes = 0

        # Current part state
        part_headers: dict[str, str] = {}
        part_name: str | None = None
        part_filename: str | None = None
        part_is_empty_file = False
        part_content_type: str = "application/octet-stream"
        part_spool: tempfile.SpooledTemporaryFile[bytes] | None = None
        part_field_value: bytearray | None = None
        part_file_bytes = 0
        stream_eof = False

        async def get_next_chunk() -> bytes | None:
            nonlocal total_request_bytes, stream_eof
            if stream_eof:
                return None
            chunk: bytes = b""
            if isinstance(stream, AsyncIterator):
                try:
                    chunk = await anext(stream)
                except StopAsyncIteration:
                    stream_eof = True
                    return None
            else:
                msg = await stream()
                if msg.get("type") == "http.disconnect":
                    raise ClientDisconnect("Client disconnected while reading multipart upload body.")
                chunk = msg.get("body", b"")
                if not chunk and not msg.get("more_body", False):
                    return None
                if not msg.get("more_body", False):
                    stream_eof = True
                    if not chunk:
                        return None

            if chunk:
                total_request_bytes += len(chunk)
                if total_request_bytes > self.max_request_size:
                    raise FileTooLargeError(
                        f"Request payload exceeds maximum allowed size of {self.max_request_size} bytes."
                    )
            return chunk

        try:
            # Read until genuine initial delimiter (must be followed by CRLF or '--')
            init_search_pos = 0
            while True:
                init_idx = buffer.find(self.delimiter, init_search_pos)
                if init_idx != -1:
                    valid_prefix = init_idx == 0 or buffer[init_idx - 1 : init_idx] == b"\n"
                    after_init = init_idx + len(self.delimiter)
                    while len(buffer) < after_init + 2:
                        chunk = await get_next_chunk()
                        if chunk is None:
                            raise MalformedMultipartError(
                                "Stream ended before initial multipart boundary was found."
                            )
                        buffer.extend(chunk)
                    init_suffix = bytes(buffer[after_init : after_init + 2])
                    if valid_prefix and init_suffix in (b"--", b"\r\n"):
                        buffer = buffer[after_init:]
                        break
                    init_search_pos = init_idx + 2
                    continue
                chunk = await get_next_chunk()
                if chunk is None:
                    raise MalformedMultipartError(
                        "Stream ended before initial multipart boundary was found."
                    )
                buffer.extend(chunk)

            if buffer.startswith(b"--"):
                return form_data

            if buffer.startswith(b"\r\n"):
                buffer = buffer[2:]

            boundary_marker = b"\r\n" + self.delimiter
            marker_len = len(boundary_marker)
            guard_len = marker_len + 2

            part_count = 0
            while True:
                part_count += 1
                if part_count > self.max_parts:
                    raise FileTooLargeError(
                        f"Multipart request exceeds maximum allowed part count of {self.max_parts}."
                    )

                # Read part headers with explicit header-size bound
                while _HEADER_SPLIT not in buffer:
                    if len(buffer) > self.max_part_header_size:
                        raise FileTooLargeError(
                            f"Multipart part headers exceed maximum allowed size of {self.max_part_header_size} bytes."
                        )
                    chunk = await get_next_chunk()
                    if chunk is None:
                        raise MalformedMultipartError("Unexpected end of stream while parsing part headers.")
                    buffer.extend(chunk)

                header_end = buffer.find(_HEADER_SPLIT)
                if header_end > self.max_part_header_size:
                    raise FileTooLargeError(
                        f"Multipart part headers exceed maximum allowed size of {self.max_part_header_size} bytes."
                    )
                raw_headers = buffer[:header_end]
                buffer = buffer[header_end + len(_HEADER_SPLIT) :]

                part_headers.clear()
                for line in raw_headers.split(_LINE_SPLIT):
                    if not line:
                        continue
                    colon_idx = line.find(b":")
                    if colon_idx != -1:
                        h_name = line[:colon_idx].decode("latin-1").strip().lower()
                        h_val = line[colon_idx + 1 :].decode("latin-1").strip()
                        part_headers[h_name] = h_val

                cd = part_headers.get("content-disposition", "")
                part_name = None
                part_filename = None
                part_is_empty_file = False
                raw_part_ct = part_headers.get("content-type")

                name_m = _CD_NAME_RE.search(cd)
                if name_m is not None:
                    part_name = name_m.group(1) or name_m.group(2)

                has_filename, raw_fname = _extract_cd_filename(cd)
                if has_filename:
                    part_content_type = raw_part_ct or "application/octet-stream"
                    if raw_fname == "":
                        part_is_empty_file = True
                        part_file_bytes = 0
                    else:
                        part_filename = _sanitize_part_filename(raw_fname)
                        part_spool = _open_part_spool(self.memory_limit, self.temp_dir)
                        part_file_bytes = 0
                else:
                    part_content_type = raw_part_ct or "text/plain"
                    part_field_value = bytearray()

                # Read body of current part until genuine boundary_marker followed by '--' or CRLF
                search_pos = 0
                while True:
                    matched_idx = -1
                    while True:
                        delim_idx = buffer.find(boundary_marker, search_pos)
                        if delim_idx == -1:
                            break
                        after_idx = delim_idx + marker_len
                        while len(buffer) < after_idx + 2:
                            chunk = await get_next_chunk()
                            if chunk is None:
                                raise MalformedMultipartError(
                                    "Unexpected end of stream: missing closing multipart boundary."
                                )
                            buffer.extend(chunk)
                        suffix = bytes(buffer[after_idx : after_idx + 2])
                        if suffix in (b"--", b"\r\n"):
                            matched_idx = delim_idx
                            break
                        search_pos = delim_idx + 2

                    if matched_idx != -1:
                        final_chunk = bytes(buffer[:matched_idx])
                        buffer = buffer[matched_idx + marker_len :]

                        if part_is_empty_file:
                            part_file_bytes += len(final_chunk)
                            if part_file_bytes > self.max_file_size:
                                raise FileTooLargeError(
                                    f"Uploaded file exceeds maximum allowed size of {self.max_file_size} bytes."
                                )
                            if part_name:
                                form_data.add_empty_file_field(part_name)
                        elif part_spool is not None:
                            part_file_bytes += len(final_chunk)
                            if part_file_bytes > self.max_file_size:
                                raise FileTooLargeError(
                                    f"Uploaded file '{part_filename}' exceeds maximum allowed size of {self.max_file_size} bytes."
                                )
                            await asyncio.to_thread(
                                _write_and_rewind_sync, part_spool, final_chunk
                            )
                            up_file = UploadedFile(
                                file=part_spool,
                                filename=part_filename or "unnamed",
                                content_type=part_content_type,
                                size=part_file_bytes,
                            )
                            if part_name:
                                form_data.add_file(part_name, up_file)
                            part_spool = None
                        elif part_field_value is not None:
                            if len(part_field_value) + len(final_chunk) > self.max_field_size:
                                raise FileTooLargeError(
                                    f"Form field '{part_name or ''}' exceeds maximum allowed size of {self.max_field_size} bytes."
                                )
                            part_field_value.extend(final_chunk)
                            val = part_field_value.decode("utf-8", errors="replace")
                            if part_name:
                                form_data.add_field(part_name, val)
                            part_field_value = None
                        break
                    else:
                        # Flush safe portion while retaining guard_len bytes to inspect future suffix
                        if len(buffer) > guard_len:
                            safe_len = len(buffer) - guard_len
                            safe_chunk = bytes(buffer[:safe_len])
                            buffer = buffer[safe_len:]

                            if part_is_empty_file:
                                part_file_bytes += len(safe_chunk)
                                if part_file_bytes > self.max_file_size:
                                    raise FileTooLargeError(
                                        f"Uploaded file exceeds maximum allowed size of {self.max_file_size} bytes."
                                    )
                            elif part_spool is not None:
                                part_file_bytes += len(safe_chunk)
                                if part_file_bytes > self.max_file_size:
                                    raise FileTooLargeError(
                                        f"Uploaded file '{part_filename}' exceeds maximum allowed size of {self.max_file_size} bytes."
                                    )
                                await asyncio.to_thread(part_spool.write, safe_chunk)
                            elif part_field_value is not None:
                                if len(part_field_value) + len(safe_chunk) > self.max_field_size:
                                    raise FileTooLargeError(
                                        f"Form field '{part_name or ''}' exceeds maximum allowed size of {self.max_field_size} bytes."
                                    )
                                part_field_value.extend(safe_chunk)

                        search_pos = 0
                        chunk = await get_next_chunk()
                        if chunk is None:
                            raise MalformedMultipartError("Unexpected end of stream: missing closing multipart boundary.")
                        buffer.extend(chunk)

                # Check if closing boundary
                if buffer.startswith(b"--"):
                    break

                if buffer.startswith(b"\r\n"):
                    buffer = buffer[2:]

            return form_data
        except BaseException as exc:
            try:
                await form_data.close()
            finally:
                if part_spool is not None and not part_spool.closed:
                    if isinstance(exc, asyncio.CancelledError):
                        try:
                            part_spool.close()
                        except OSError:
                            pass
                    else:
                        try:
                            await asyncio.to_thread(part_spool.close)
                        except OSError:
                            pass
                        except BaseException:
                            if not part_spool.closed:
                                try:
                                    part_spool.close()
                                except OSError:
                                    pass
                            raise
            raise
