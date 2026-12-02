from __future__ import annotations

import re
from collections.abc import Sequence
from dataclasses import dataclass
from typing import Any, ClassVar

from swiftpy.core.config import ConfigurationError
from swiftpy.filesystem.uploads.uploaded_file import UploadedFile
from swiftpy.filesystem.uploads.validators import (
    container_mimes_for_extension,
    extensions_for_mime,
    has_magic_signature,
    has_valid_image_container_header,
    inspect_uploaded_file,
    is_binary_extension,
    is_executable_extension,
    is_executable_mime,
    is_image_mime,
    is_text_extension,
    is_text_plain_compatible_extension,
    mimes_for_extension,
    normalize_mime,
    verify_ooxml_archive,
)

_EXT_TOKEN_RE = re.compile(r"^[a-z0-9][a-z0-9.+-]*$")
_MIME_PART_RE = re.compile(r"^[a-z0-9!*][a-z0-9!#$&^_.+-]*$")
_OOXML_MIME_TO_EXT: dict[str, str] = {
    "application/vnd.openxmlformats-officedocument.wordprocessingml.document": "docx",
    "application/vnd.openxmlformats-officedocument.spreadsheetml.sheet": "xlsx",
    "application/vnd.openxmlformats-officedocument.presentationml.presentation": "pptx",
}
_OOXML_MIMES: frozenset[str] = frozenset(_OOXML_MIME_TO_EXT)
_EXEC_EXT_TO_MIMES: dict[str, frozenset[str]] = {
    "exe": frozenset(("application/x-msdownload",)),
    "dll": frozenset(("application/x-msdownload",)),
    "com": frozenset(("application/x-msdownload",)),
    "scr": frozenset(("application/x-msdownload",)),
    "elf": frozenset(("application/x-executable",)),
    "so": frozenset(("application/x-executable",)),
}
_GENERIC_MIME = "application/octet-stream"
_SVG_COMPATIBLE_DECLARED_MIMES: frozenset[str] = frozenset(
    {_GENERIC_MIME, "image/svg+xml", "application/xml"}
)


def _flatten_str_args(
    items: Sequence[str | Sequence[str]],
    *,
    rule_name: str,
) -> list[str]:
    if not items:
        raise ConfigurationError(
            f"{rule_name} rule requires at least one argument."
        )
    tokens: list[str] = []
    for item in items:
        if isinstance(item, str):
            for part in item.split(","):
                cleaned = part.strip()
                if cleaned:
                    tokens.append(cleaned)
        elif isinstance(item, Sequence):
            for sub in item:
                if not isinstance(sub, str):
                    raise ConfigurationError(
                        f"{rule_name} rule arguments must be strings, got {type(sub).__name__}."
                    )
                for part in sub.split(","):
                    cleaned = part.strip()
                    if cleaned:
                        tokens.append(cleaned)
        else:
            raise ConfigurationError(
                f"{rule_name} rule arguments must be strings, got {type(item).__name__}."
            )
    if not tokens:
        raise ConfigurationError(
            f"{rule_name} rule requires at least one non-empty argument."
        )
    return tokens


def _normalize_token_input(
    values: Sequence[str] | str,
    *,
    rule_name: str,
) -> list[str]:
    if isinstance(values, str):
        return _flatten_str_args((values,), rule_name=rule_name)
    if isinstance(values, Sequence):
        return _flatten_str_args(tuple(values), rule_name=rule_name)
    raise ConfigurationError(
        f"{rule_name} rule expects a string or sequence of strings, got {type(values).__name__}."
    )


@dataclass(frozen=True, slots=True)
class _MimeTokenSpec:
    raw: str
    allowed_exts: frozenset[str]
    magic_mimes: frozenset[str]
    declared_mimes: frozenset[str]
    is_svg: bool
    is_text: bool
    is_exec: bool
    is_custom: bool
    exec_mimes: frozenset[str] = frozenset()
    ooxml_ext: str | None = None


def _build_mime_token_spec(raw_token: str) -> _MimeTokenSpec:
    tok = raw_token.strip().lower()
    if not tok:
        raise ConfigurationError("mimes rule cannot contain empty tokens.")

    if "/" in tok:
        parts = tok.split("/")
        if (
            len(parts) != 2
            or not parts[0]
            or not parts[1]
            or "*" in tok
            or not _MIME_PART_RE.fullmatch(parts[0])
            or not _MIME_PART_RE.fullmatch(parts[1])
        ):
            raise ConfigurationError(
                f"Invalid MIME token '{raw_token}' in mimes rule."
            )
        norm_mime = normalize_mime(tok)
        exts = frozenset(extensions_for_mime(norm_mime))
        ooxml_ext = _OOXML_MIME_TO_EXT.get(norm_mime)
        if ooxml_ext is not None:
            magic = frozenset(("application/zip",))
            declared = frozenset((norm_mime, "application/zip"))
        elif has_magic_signature(norm_mime):
            magic = frozenset((norm_mime,))
            declared = frozenset((norm_mime,))
        else:
            magic = frozenset()
            declared = frozenset((norm_mime,))
        is_text = bool(exts) and all(is_text_extension(e) for e in exts)
        if is_text and any(is_text_plain_compatible_extension(e) for e in exts):
            declared = declared | frozenset(("text/plain",))
        if norm_mime == "text/csv":
            declared = declared | frozenset(("application/vnd.ms-excel",))
        is_exec = is_executable_mime(norm_mime)
        exec_mimes = frozenset((norm_mime,)) if is_exec else frozenset()
        return _MimeTokenSpec(
            raw=tok,
            allowed_exts=exts,
            magic_mimes=magic,
            declared_mimes=declared,
            is_svg=(norm_mime == "image/svg+xml"),
            is_text=is_text,
            is_exec=is_exec,
            is_custom=(not exts and not magic and not is_exec and norm_mime != "image/svg+xml"),
            exec_mimes=exec_mimes,
            ooxml_ext=ooxml_ext,
        )

    clean_ext = tok.lstrip(".")
    if not clean_ext or not _EXT_TOKEN_RE.fullmatch(clean_ext):
        raise ConfigurationError(
            f"Invalid file type token '{raw_token}' in mimes rule."
        )

    mapped_mimes = mimes_for_extension(clean_ext)
    norm_mimes = frozenset(normalize_mime(m) for m in mapped_mimes)
    ooxml_ext = None

    if clean_ext in {"docx", "xlsx", "pptx"}:
        ooxml_ext = clean_ext
        allowed_exts = frozenset((clean_ext,))
        magic = frozenset(("application/zip",))
        declared = norm_mimes | frozenset(("application/zip",))
    elif clean_ext in {"doc", "xls", "ppt"}:
        allowed_exts = frozenset((clean_ext,))
        magic = norm_mimes
        declared = norm_mimes
    else:
        ext_group: set[str] = {clean_ext}
        for nm in norm_mimes:
            ext_group.update(extensions_for_mime(nm))
        allowed_exts = frozenset(ext_group)
        magic = frozenset(m for m in norm_mimes if has_magic_signature(m))
        declared = norm_mimes

    is_text = is_text_extension(clean_ext)
    if is_text and is_text_plain_compatible_extension(clean_ext):
        declared = declared | frozenset(("text/plain",))
    if clean_ext == "csv":
        declared = declared | frozenset(("application/vnd.ms-excel",))

    is_exec = is_executable_extension(clean_ext)
    exec_mimes = _EXEC_EXT_TO_MIMES.get(clean_ext, frozenset())
    if is_exec:
        declared = declared | exec_mimes

    return _MimeTokenSpec(
        raw=clean_ext,
        allowed_exts=allowed_exts,
        magic_mimes=magic,
        declared_mimes=declared,
        is_svg=(clean_ext == "svg"),
        is_text=is_text,
        is_exec=is_exec,
        is_custom=(not mapped_mimes and not is_exec),
        exec_mimes=exec_mimes,
        ooxml_ext=ooxml_ext,
    )


def _match_mime_pattern(mime: str, pattern: str) -> bool:
    norm_mime = normalize_mime(mime)
    norm_pat = normalize_mime(pattern)
    if norm_pat == "*/*":
        return True
    if norm_pat.endswith("/*"):
        return norm_mime.startswith(norm_pat[:-1])
    return norm_mime == norm_pat


def _pattern_requires_magic(pattern: str) -> bool:
    norm_pat = normalize_mime(pattern)
    if norm_pat.endswith("/*"):
        prefix = norm_pat[:-1]
        return prefix in {"audio/", "video/"}
    return has_magic_signature(norm_pat)


def _pattern_is_text_or_structured(pattern: str) -> bool:
    norm_pat = normalize_mime(pattern)
    return (
        norm_pat.startswith("text/")
        or norm_pat
        in {
            "application/json",
            "application/yaml",
            "application/xml",
            "application/javascript",
            "application/rtf",
        }
    )


class FileRule:
    """Validates that a field is a valid, open UploadedFile instance."""

    is_file_rule: ClassVar[bool] = True

    def validate(self, field: str, value: Any, data: dict[str, Any]) -> bool:
        return isinstance(value, UploadedFile) and not value.is_closed

    def message(self, field: str) -> str:
        return f"The {field} field must be a valid uploaded file."


class ImageRule:
    """
    Validates that a field is an UploadedFile whose leading magic signature,
    container header metadata, extension, and declared Content-Type match a supported image format.

    Note: Checks bounded leading bytes (signature + container header metadata such as
    PNG IHDR+CRC or WebP RIFF chunk tags) and does NOT perform full-file image decoding.
    SVG uploads are rejected by default and require explicit `allow_svg=True` opt-in
    (which validates `<svg>` header structure but does NOT sanitize SVG contents).
    """

    is_file_rule: ClassVar[bool] = True

    def __init__(self, *, allow_svg: bool = False) -> None:
        self.allow_svg = allow_svg

    async def validate(self, field: str, value: Any, data: dict[str, Any]) -> bool:
        if not isinstance(value, UploadedFile):
            return False
        info = await inspect_uploaded_file(value)
        if info is None or not info.header:
            return False

        image_detected = [
            m
            for m in info.detected_mimes
            if is_image_mime(m, allow_svg=False)
            and has_valid_image_container_header(info.header, m)
        ]
        if image_detected:
            if info.extension:
                ext_mimes = {normalize_mime(m) for m in mimes_for_extension(info.extension)}
                if not ext_mimes.intersection(image_detected):
                    return False
            return not (
                info.declared_mime
                and info.declared_mime != _GENERIC_MIME
                and info.declared_mime not in image_detected
            )

        if self.allow_svg and info.is_svg:
            if info.extension and info.extension != "svg":
                return False
            return not (
                info.declared_mime
                and info.declared_mime not in _SVG_COMPATIBLE_DECLARED_MIMES
            )

        return False

    def message(self, field: str) -> str:
        return f"The {field} field must be an image."


class MimesRule:
    """
    Validates an UploadedFile against short format/extension names (e.g. 'jpg,jpeg,png,gif')
    with magic-byte and anti-spoofing verification for known formats.
    """

    is_file_rule: ClassVar[bool] = True

    def __init__(self, types: Sequence[str] | str) -> None:
        raw_tokens = _normalize_token_input(types, rule_name="mimes")
        specs: list[_MimeTokenSpec] = []
        display: list[str] = []
        seen_display: set[str] = set()
        for tok in raw_tokens:
            spec = _build_mime_token_spec(tok)
            specs.append(spec)
            if spec.raw not in seen_display:
                seen_display.add(spec.raw)
                display.append(spec.raw)
        self.types: tuple[str, ...] = tuple(display)
        self._specs: tuple[_MimeTokenSpec, ...] = tuple(specs)

    async def validate(self, field: str, value: Any, data: dict[str, Any]) -> bool:
        if not isinstance(value, UploadedFile):
            return False
        info = await inspect_uploaded_file(value)
        if info is None:
            return False

        ext = info.extension
        declared_mime = info.declared_mime

        if info.is_executable:
            exec_mime = info.executable_mime
            return bool(
                exec_mime
                and any(
                    spec.is_exec
                    and exec_mime in spec.exec_mimes
                    and (not ext or ext in spec.allowed_exts)
                    and (
                        not declared_mime
                        or declared_mime == _GENERIC_MIME
                        or declared_mime in spec.declared_mimes
                    )
                    for spec in self._specs
                )
            )

        if info.detected_mimes:
            valid_detected = tuple(
                m
                for m in info.detected_mimes
                if not is_image_mime(m, allow_svg=False)
                or has_valid_image_container_header(info.header, m)
            )
            if not valid_detected:
                return False
            for spec in self._specs:
                if not spec.magic_mimes.intersection(valid_detected):
                    continue
                if ext and ext not in spec.allowed_exts:
                    continue
                if (
                    declared_mime
                    and declared_mime != _GENERIC_MIME
                    and declared_mime not in spec.declared_mimes
                ):
                    continue
                if spec.ooxml_ext is not None and not await verify_ooxml_archive(
                    value, spec.ooxml_ext
                ):
                    continue
                return True
            return False

        if info.is_svg:
            return any(
                spec.is_svg
                and (not ext or ext == "svg")
                and (
                    not declared_mime
                    or declared_mime in _SVG_COMPATIBLE_DECLARED_MIMES
                )
                for spec in self._specs
            )

        if not info.header:
            for spec in self._specs:
                if not spec.is_text:
                    continue
                if ext:
                    if ext not in spec.allowed_exts:
                        continue
                else:
                    if not declared_mime or declared_mime not in spec.declared_mimes:
                        continue
                    if declared_mime == "text/plain" and "txt" not in spec.allowed_exts:
                        continue
                if (
                    declared_mime
                    and declared_mime != _GENERIC_MIME
                    and declared_mime not in spec.declared_mimes
                ):
                    continue
                return True
            return False

        for spec in self._specs:
            if spec.magic_mimes or spec.is_svg:
                continue
            if spec.is_text:
                if not info.is_valid_text:
                    continue
                if "xml" in spec.allowed_exts and info.has_ambiguous_xml_prolog:
                    continue
                if ext:
                    if ext not in spec.allowed_exts:
                        continue
                else:
                    if not declared_mime or declared_mime not in spec.declared_mimes:
                        continue
                    if declared_mime == "text/plain" and "txt" not in spec.allowed_exts:
                        continue
                if (
                    declared_mime
                    and declared_mime != _GENERIC_MIME
                    and declared_mime not in spec.declared_mimes
                ):
                    continue
                return True
            if spec.is_custom:
                if ext:
                    if ext not in spec.allowed_exts:
                        continue
                elif not declared_mime or declared_mime not in spec.declared_mimes:
                    continue
                if declared_mime and declared_mime != _GENERIC_MIME:
                    if has_magic_signature(declared_mime):
                        continue
                    if spec.declared_mimes and declared_mime not in spec.declared_mimes:
                        continue
                return True

        return False

    def message(self, field: str) -> str:
        return f"The {field} field must be a file of type: {', '.join(self.types)}."


class MimeTypesRule:
    """
    Validates an UploadedFile against explicit MIME types or wildcards
    (e.g. 'image/jpeg,image/png' or 'image/*').
    """

    is_file_rule: ClassVar[bool] = True

    def __init__(self, types: Sequence[str] | str) -> None:
        raw_tokens = _normalize_token_input(types, rule_name="mimetypes")
        cleaned: list[str] = []
        seen: set[str] = set()
        for tok in raw_tokens:
            low = tok.strip().lower()
            parts = low.split("/")
            if (
                len(parts) != 2
                or not parts[0]
                or not parts[1]
                or not _MIME_PART_RE.fullmatch(parts[0])
                or not _MIME_PART_RE.fullmatch(parts[1])
            ):
                raise ConfigurationError(
                    f"mimetypes rule requires valid 'type/subtype' patterns, got '{tok}'."
                )
            if low not in seen:
                seen.add(low)
                cleaned.append(low)
        self.types: tuple[str, ...] = tuple(cleaned)

    async def validate(self, field: str, value: Any, data: dict[str, Any]) -> bool:
        if not isinstance(value, UploadedFile):
            return False
        info = await inspect_uploaded_file(value)
        if info is None:
            return False

        ext = info.extension
        declared_mime = info.declared_mime

        if info.is_executable:
            exec_mime = info.executable_mime
            if exec_mime is None:
                return False
            return any(
                (
                    pat == "*/*"
                    or (
                        is_executable_mime(pat)
                        and _match_mime_pattern(exec_mime, pat)
                    )
                )
                and (
                    not declared_mime
                    or declared_mime == _GENERIC_MIME
                    or declared_mime == exec_mime
                )
                for pat in self.types
            )

        if info.detected_mimes:
            valid_detected = tuple(
                m
                for m in info.detected_mimes
                if not is_image_mime(m, allow_svg=False)
                or has_valid_image_container_header(info.header, m)
            )
            if not valid_detected:
                return False

            effective_detected: set[str] = set(valid_detected)
            if valid_detected == ("application/zip",) and ext in {"docx", "xlsx", "pptx"}:
                if not await verify_ooxml_archive(value, ext):
                    return False
                ooxml_mimes = {normalize_mime(m) for m in mimes_for_extension(ext)}
                effective_detected = ooxml_mimes
                valid_declared = ooxml_mimes | {"application/zip"}
            elif valid_detected == ("application/zip",) and not ext:
                matched_ooxml: set[str] = set()
                for ooxml_mime, ooxml_ext in _OOXML_MIME_TO_EXT.items():
                    if any(
                        _match_mime_pattern(ooxml_mime, pat) for pat in self.types
                    ) and await verify_ooxml_archive(value, ooxml_ext):
                        matched_ooxml.add(ooxml_mime)
                if matched_ooxml:
                    effective_detected = matched_ooxml
                    valid_declared = matched_ooxml | {"application/zip"}
                else:
                    valid_declared = set(effective_detected)
            else:
                valid_declared = set(effective_detected)

            if ext:
                ext_container = set(container_mimes_for_extension(ext))
                ext_norms = {normalize_mime(m) for m in mimes_for_extension(ext)}
                if not ext_container.intersection(valid_detected):
                    return False
                candidate_mimes = ext_norms & effective_detected
            else:
                candidate_mimes = effective_detected

            if not candidate_mimes:
                return False
            if not any(_match_mime_pattern(cm, pat) for cm in candidate_mimes for pat in self.types):
                return False
            return not (
                declared_mime
                and declared_mime != _GENERIC_MIME
                and declared_mime not in valid_declared
            )

        if info.is_svg:
            if ext and ext != "svg":
                return False
            if declared_mime and declared_mime not in _SVG_COMPATIBLE_DECLARED_MIMES:
                return False
            return any(_match_mime_pattern("image/svg+xml", pat) for pat in self.types)

        if not declared_mime:
            return False

        matching_patterns = [
            pat for pat in self.types if _match_mime_pattern(declared_mime, pat)
        ]
        if not matching_patterns:
            return False

        if has_magic_signature(declared_mime):
            return False

        if declared_mime == _GENERIC_MIME and not any(
            pat in {_GENERIC_MIME, "*/*"} for pat in matching_patterns
        ):
            return False

        if all(_pattern_requires_magic(pat) for pat in matching_patterns):
            return False

        if normalize_mime(declared_mime) == "image/svg+xml":
            return False
        if declared_mime.startswith("image/") and declared_mime != "image/svg+xml":
            return False

        if is_binary_extension(ext) or ext == "svg":
            return False

        if (declared_mime == "application/xml" or ext == "xml") and info.has_ambiguous_xml_prolog:
            return False

        if ext and is_text_extension(ext):
            ext_norms = {normalize_mime(m) for m in mimes_for_extension(ext)}
            if (
                declared_mime != _GENERIC_MIME
                and declared_mime not in ext_norms
                and not (
                    declared_mime == "text/plain"
                    and is_text_plain_compatible_extension(ext)
                )
            ):
                return False

        if (
            any(_pattern_is_text_or_structured(pat) for pat in matching_patterns)
            or declared_mime.startswith("text/")
        ):
            return info.is_valid_text

        return True

    def message(self, field: str) -> str:
        return (
            f"The {field} field must be a file of MIME type: {', '.join(self.types)}."
        )


class ExtensionsRule:
    """Validates an UploadedFile's sanitized filename extension."""

    is_file_rule: ClassVar[bool] = True

    def __init__(self, extensions: Sequence[str] | str) -> None:
        raw_tokens = _normalize_token_input(extensions, rule_name="extensions")
        cleaned: list[str] = []
        seen: set[str] = set()
        for tok in raw_tokens:
            ext = tok.strip().lstrip(".").lower()
            if not ext or not _EXT_TOKEN_RE.fullmatch(ext):
                raise ConfigurationError(
                    f"Invalid file extension '{tok}' in extensions rule."
                )
            if ext not in seen:
                seen.add(ext)
                cleaned.append(ext)
        self.extensions: tuple[str, ...] = tuple(cleaned)
        self._allowed: frozenset[str] = frozenset(cleaned)

    def validate(self, field: str, value: Any, data: dict[str, Any]) -> bool:
        if not isinstance(value, UploadedFile) or value.is_closed:
            return False
        return value.extension.lower() in self._allowed

    def message(self, field: str) -> str:
        return (
            f"The {field} field must have one of the following extensions: "
            f"{', '.join(self.extensions)}."
        )


def file() -> FileRule:
    """Helper to instantiate FileRule."""
    return FileRule()


def image(*, allow_svg: bool = False) -> ImageRule:
    """Helper to instantiate ImageRule."""
    return ImageRule(allow_svg=allow_svg)


def mimes(*types: str | Sequence[str]) -> MimesRule:
    """Helper to instantiate MimesRule from extension names or MIME tokens."""
    return MimesRule(_flatten_str_args(types, rule_name="mimes"))


def mimetypes(*types: str | Sequence[str]) -> MimeTypesRule:
    """Helper to instantiate MimeTypesRule from explicit MIME patterns."""
    return MimeTypesRule(_flatten_str_args(types, rule_name="mimetypes"))


def extensions(*exts: str | Sequence[str]) -> ExtensionsRule:
    """Helper to instantiate ExtensionsRule."""
    return ExtensionsRule(_flatten_str_args(exts, rule_name="extensions"))


__all__ = [
    "ExtensionsRule",
    "FileRule",
    "ImageRule",
    "MimeTypesRule",
    "MimesRule",
    "extensions",
    "file",
    "image",
    "mimes",
    "mimetypes",
]
