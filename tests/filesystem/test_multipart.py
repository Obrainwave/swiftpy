from __future__ import annotations

import asyncio
import tempfile
from collections.abc import AsyncIterator
from typing import Any

import pytest

import swiftpy.filesystem.uploads.handlers as handlers_mod
from swiftpy.filesystem.exceptions import (
    FileTooLargeError,
    MalformedMultipartError,
)
from swiftpy.filesystem.uploads.handlers import FormData, MultipartParser
from swiftpy.filesystem.uploads.uploaded_file import UploadedFile
from swiftpy.http.request import Request


@pytest.mark.asyncio
async def test_parse_multipart_stream() -> None:
    boundary = b"----WebKitFormBoundary7MA4YWxkTrZu0gW"
    content_type = f"multipart/form-data; boundary={boundary.decode()}"

    extracted_boundary = MultipartParser.extract_boundary(content_type)
    assert extracted_boundary == boundary

    body_payload = (
        b"------WebKitFormBoundary7MA4YWxkTrZu0gW\r\n"
        b'Content-Disposition: form-data; name="username"\r\n\r\n'
        b"john_doe\r\n"
        b"------WebKitFormBoundary7MA4YWxkTrZu0gW\r\n"
        b'Content-Disposition: form-data; name="avatar"; filename="avatar.png"\r\n'
        b"Content-Type: image/png\r\n\r\n"
        b"\x89PNG\r\n\x1a\nfake_image_bytes\r\n"
        b"------WebKitFormBoundary7MA4YWxkTrZu0gW--\r\n"
    )

    async def stream_generator() -> AsyncIterator[bytes]:
        chunk_size = 32
        for i in range(0, len(body_payload), chunk_size):
            yield body_payload[i : i + chunk_size]

    parser = MultipartParser(boundary)
    form_data = await parser.parse(stream_generator())

    try:
        assert form_data.get("username") == "john_doe"

        avatar = form_data.get_file("avatar")
        assert avatar is not None
        assert avatar.filename == "avatar.png"
        assert avatar.content_type == "image/png"
        assert avatar.extension == "png"
        assert await avatar.read() == b"\x89PNG\r\n\x1a\nfake_image_bytes"
    finally:
        await form_data.close()


@pytest.mark.asyncio
async def test_multipart_enforces_request_size_limit() -> None:
    boundary = b"----WebKitBoundary"
    body_payload = (
        b"------WebKitBoundary\r\n"
        b'Content-Disposition: form-data; name="data"\r\n\r\n'
        b"large_payload_exceeding_limit\r\n"
        b"------WebKitBoundary--\r\n"
    )

    async def stream_gen() -> AsyncIterator[bytes]:
        yield body_payload

    parser = MultipartParser(boundary, max_request_size=20)
    with pytest.raises(FileTooLargeError):
        await parser.parse(stream_gen())


@pytest.mark.asyncio
async def test_multipart_enforces_file_size_limit() -> None:
    boundary = b"----WebKitBoundary"
    body_payload = (
        b"------WebKitBoundary\r\n"
        b'Content-Disposition: form-data; name="doc"; filename="doc.txt"\r\n'
        b"Content-Type: text/plain\r\n\r\n"
        b"1234567890\r\n"
        b"------WebKitBoundary--\r\n"
    )

    async def stream_gen() -> AsyncIterator[bytes]:
        yield body_payload

    parser = MultipartParser(boundary, max_file_size=5)
    with pytest.raises(FileTooLargeError):
        await parser.parse(stream_gen())


@pytest.mark.asyncio
async def test_multipart_streaming_rejection_midstream_prevents_unlimited_consumption() -> None:
    """Verify that an oversized file upload is rejected mid-stream without consuming infinite data."""
    boundary = b"----StreamBoundary"
    header = (
        b"------StreamBoundary\r\n"
        b'Content-Disposition: form-data; name="video"; filename="large.mp4"\r\n'
        b"Content-Type: video/mp4\r\n\r\n"
    )

    chunks_yielded = 0

    async def infinite_stream() -> AsyncIterator[bytes]:
        nonlocal chunks_yielded
        yield header
        chunks_yielded += 1
        # Stream 100 KB chunks endlessly
        chunk = b"V" * 1024 * 100
        for _ in range(1000):
            chunks_yielded += 1
            yield chunk

    # Limit file size to 250 KB
    parser = MultipartParser(boundary, max_file_size=250 * 1024)

    with pytest.raises(FileTooLargeError):
        await parser.parse(infinite_stream())

    # Ensure parser aborted early: yielded chunks should be <= 5, not 1000!
    assert chunks_yielded <= 5


@pytest.mark.asyncio
async def test_multipart_missing_boundary_raises_malformed() -> None:
    with pytest.raises(MalformedMultipartError):
        MultipartParser.extract_boundary("multipart/form-data; charset=utf-8")


@pytest.mark.asyncio
async def test_multipart_truncated_body_raises_malformed() -> None:
    boundary = b"----TruncatedBoundary"
    truncated = (
        b"------TruncatedBoundary\r\n"
        b'Content-Disposition: form-data; name="avatar"; filename="photo.jpg"\r\n'
        b"Content-Type: image/jpeg\r\n\r\n"
        b"partial_bytes_without_closing_boundary"
    )

    async def stream_gen() -> AsyncIterator[bytes]:
        yield truncated

    parser = MultipartParser(boundary)
    with pytest.raises(MalformedMultipartError):
        await parser.parse(stream_gen())


@pytest.mark.asyncio
async def test_multipart_dos_bounds_header_size_parts_and_content_length() -> None:
    boundary = b"----DosBound"

    # 1. Oversized part header exceeding max_part_header_size -> FileTooLargeError
    huge_header_body = (
        b"------DosBound\r\n"
        b'Content-Disposition: form-data; name="a"\r\n'
        + b"X-Pad: "
        + (b"A" * 512)
        + b"\r\n\r\nhello\r\n------DosBound--\r\n"
    )

    async def _gen_header() -> AsyncIterator[bytes]:
        yield huge_header_body

    with pytest.raises(FileTooLargeError, match="part headers"):
        await MultipartParser(boundary, max_part_header_size=256).parse(_gen_header())

    # 2. Excessive part count exceeding max_parts -> FileTooLargeError
    many_parts = b"".join(
        b'------DosBound\r\nContent-Disposition: form-data; name="f'
        + str(i).encode()
        + b'"\r\n\r\nv\r\n'
        for i in range(5)
    ) + b"------DosBound--\r\n"

    async def _gen_many() -> AsyncIterator[bytes]:
        yield many_parts

    with pytest.raises(FileTooLargeError, match="part count"):
        await MultipartParser(boundary, max_parts=3).parse(_gen_many())

    # 3. Request.form() upfront Content-Length check rejects before invoking receive()
    receive_called = 0

    async def _never_called() -> dict[str, Any]:
        nonlocal receive_called
        receive_called += 1
        return {"type": "http.request", "body": b"", "more_body": False}

    req = Request(
        {
            "type": "http",
            "method": "POST",
            "path": "/upload",
            "headers": [
                (b"content-type", b"multipart/form-data; boundary=----DosBound"),
                (b"content-length", b"99999999"),
            ],
        },
        _never_called,
        max_body_size=1024,
    )
    with pytest.raises(FileTooLargeError):
        await req.form()
    assert receive_called == 0


@pytest.mark.asyncio
async def test_multipart_rfc5987_and_unquoted_filename_support() -> None:
    boundary = b"----Rfc5987Bound"
    body = (
        b"------Rfc5987Bound\r\n"
        b"Content-Disposition: form-data; name=photo; filename*=UTF-8''caf%C3%A9.png\r\n"
        b"Content-Type: image/png\r\n\r\n"
        b"\x89PNG\r\n\x1a\npayload\r\n"
        b"------Rfc5987Bound\r\n"
        b"Content-Disposition: form-data; name=plain; filename=avatar.jpg\r\n\r\n"
        b"\xff\xd8\xff\xe0\r\n"
        b"------Rfc5987Bound--\r\n"
    )

    async def _gen() -> AsyncIterator[bytes]:
        yield body

    form = await MultipartParser(boundary).parse(_gen())
    try:
        photo = form.get_file("photo")
        plain = form.get_file("plain")
        assert photo is not None and photo.filename == "café.png"
        assert plain is not None and plain.filename == "avatar.jpg"
        assert plain.content_type == "application/octet-stream"
    finally:
        await form.close()


@pytest.mark.asyncio
async def test_form_data_and_parser_close_all_spools_under_cancellation(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    # 1. FormData.close() interrupted by CancelledError on file #0 still closes file #0 AND file #1
    with (
        tempfile.SpooledTemporaryFile(max_size=10) as s0,
        tempfile.SpooledTemporaryFile(max_size=10) as s1,
    ):
        s0.write(b"0123456789abcdef")
        s1.write(b"0123456789abcdef")
        u0 = UploadedFile(s0, "a.bin", "application/octet-stream", 16)
        u1 = UploadedFile(s1, "b.bin", "application/octet-stream", 16)

        async def _cancelled_close() -> None:
            raise asyncio.CancelledError

        u0.close = _cancelled_close  # type: ignore[method-assign]

        fd = FormData()
        fd.add_file("f", u0)
        fd.add_file("f", u1)
        with pytest.raises(asyncio.CancelledError):
            await fd.close()
        assert s0.closed is True
        assert s1.closed is True

    # 2. MultipartParser.parse() cancelled mid-file closes both finished files and active part_spool
    boundary = b"----CancelBound"
    part1 = (
        b"------CancelBound\r\n"
        b'Content-Disposition: form-data; name="a"; filename="a.bin"\r\n\r\n'
        + b"A" * 64
        + b"\r\n"
    )
    part2_head = (
        b"------CancelBound\r\n"
        b'Content-Disposition: form-data; name="b"; filename="b.bin"\r\n\r\n'
        + b"B" * 64
    )
    opened: list[tempfile.SpooledTemporaryFile[bytes]] = []
    real_open = handlers_mod._open_part_spool

    def _spy_open_spool(
        memory_limit: int,
        temp_dir: str | None,
    ) -> tempfile.SpooledTemporaryFile[bytes]:
        sp = real_open(memory_limit, temp_dir)
        opened.append(sp)
        return sp

    async def _cancelling_stream() -> AsyncIterator[bytes]:
        yield part1
        yield part2_head
        raise asyncio.CancelledError

    monkeypatch.setattr(handlers_mod, "_open_part_spool", _spy_open_spool)
    with pytest.raises(asyncio.CancelledError):
        await MultipartParser(boundary, memory_limit=16).parse(_cancelling_stream())

    assert len(opened) == 2
    assert all(sp.closed for sp in opened)
