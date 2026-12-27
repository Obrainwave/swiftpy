from __future__ import annotations

import re
from pathlib import Path

STUBS_DIR = Path(__file__).resolve().parent
_STUB_NAME_PATTERN = re.compile(r"^[A-Za-z0-9][A-Za-z0-9._-]*$")


def _validate_stub_name(name: object, *, label: str) -> str:
    """Validate that a stub identifier is a safe single filename segment."""
    if not isinstance(name, str):
        raise TypeError(
            f"{label} name must be a str, got {type(name).__name__}."
        )
    cleaned = name.strip()
    if (
        not cleaned
        or "\x00" in cleaned
        or "/" in cleaned
        or "\\" in cleaned
        or ":" in cleaned
        or ".." in cleaned
        or not _STUB_NAME_PATTERN.fullmatch(cleaned)
    ):
        raise ValueError(f"Invalid {label} name: {name!r}")
    return cleaned


def get_stub(name: str) -> str:
    """
    Load a stub template string by name from the stubs directory.
    Supports both dotted and underscore conventions (e.g. 'migration.create' or 'migration_create').
    """
    cleaned = _validate_stub_name(name, label="stub").removesuffix(".stub")
    if not cleaned:
        raise ValueError(f"Invalid stub name: {name!r}")

    base_dir = STUBS_DIR.resolve()
    candidates = (
        base_dir / f"{cleaned}.stub",
        base_dir / f"{cleaned.replace('_', '.')}.stub",
        base_dir / f"{cleaned.replace('.', '_')}.stub",
    )
    for raw_path in candidates:
        if raw_path.is_symlink():
            raise ValueError(f"Refusing to read symlinked stub: {name!r}")
        resolved = raw_path.resolve()
        if resolved.is_relative_to(base_dir) and resolved.is_file():
            return resolved.read_text(encoding="utf-8")

    raise FileNotFoundError(f"Stub file not found for name '{name}' in {STUBS_DIR}")


def get_project_stub(name: str) -> str:
    """
    Load a project scaffolding template from ``stubs/project/``.

    Validates ``name`` against path traversal and symlinks before reading.
    """
    cleaned = _validate_stub_name(name, label="project stub")
    stem = cleaned if cleaned.endswith(".stub") else f"{cleaned}.stub"
    project_dir = (STUBS_DIR / "project").resolve()
    raw_candidate = project_dir / stem
    if raw_candidate.is_symlink():
        raise ValueError(f"Refusing to read symlinked project stub: {name!r}")

    candidate = raw_candidate.resolve()
    if not candidate.is_relative_to(project_dir) or not candidate.is_file():
        raise FileNotFoundError(
            f"Project stub file not found for name {name!r} in {project_dir}"
        )
    return candidate.read_text(encoding="utf-8")


__all__ = ["STUBS_DIR", "get_project_stub", "get_stub"]
