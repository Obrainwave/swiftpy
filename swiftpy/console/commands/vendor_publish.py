"""
Console ``vendor:publish`` command and safe file/migration publishing utilities.
"""

from __future__ import annotations

import argparse
import os
import re
import shutil
import sys
from collections.abc import Sequence
from dataclasses import dataclass
from datetime import UTC, datetime, timedelta
from pathlib import Path
from typing import TYPE_CHECKING

from swiftpy.console.loader import try_load_project_app
from swiftpy.core.packages import PackageRegistry, PublishEntry
from swiftpy.filesystem.exceptions import PathTraversalError
from swiftpy.translation.translator import Translator
from swiftpy.views.engine import ViewEngine

if TYPE_CHECKING:
    from swiftpy.core.application import Application

_EXCLUDED_DIR_NAMES = frozenset({"__pycache__", ".git"})
_EXCLUDED_FILE_SUFFIXES = frozenset({".pyc", ".pyo"})
_EXCLUDED_FILE_NAMES = frozenset({".DS_Store"})
_MIGRATION_TS_RE = re.compile(r"^(\d{4}_\d{2}_\d{2}_\d{6})_(.+)$")


def _paint(text: str, code: str) -> str:
    if sys.stdout.isatty() and "NO_COLOR" not in os.environ:
        return f"\033[{code}m{text}\033[0m"
    return text


@dataclass(frozen=True, slots=True)
class PublishOutcome:
    """Result summary produced by ``publish_entries()``."""

    published: tuple[Path, ...]
    skipped: tuple[Path, ...]


def _extract_relative_parts_under_root(
    candidate: Path,
    root: Path,
    resolved_root: Path,
) -> tuple[str, ...]:
    """
    Compute lexical segments of ``candidate`` strictly under ``root`` / ``resolved_root``,
    tolerating unresolved symlinked ancestor prefixes (such as macOS ``/var`` -> ``/private/var``).
    """
    norm_candidate = Path(os.path.normpath(str(candidate)))
    for base in (resolved_root, Path(os.path.normpath(str(root)))):
        try:
            rel = norm_candidate.relative_to(base)
        except ValueError:
            continue
        if not rel.parts or ".." in rel.parts:
            raise PathTraversalError(
                f"Publish destination '{candidate}' escapes project root '{resolved_root}'."
            )
        return rel.parts
    raise PathTraversalError(
        f"Publish destination '{candidate}' escapes project root '{resolved_root}'."
    )


def _check_no_symlink_chain(parts: Sequence[str], resolved_root: Path) -> None:
    curr = resolved_root
    for part in parts:
        curr = curr / part
        if curr.is_symlink():
            raise PathTraversalError(
                f"Refusing to publish through symlinked path '{curr}'."
            )


def _validate_destination_containment(dest: Path, root: Path) -> Path:
    resolved_root = root.resolve()
    candidate = dest if dest.is_absolute() else (resolved_root / dest)
    # Also check raw un-normalized prefix beneath root/resolved_root so stepping through a symlink with '..' is caught
    for base in (resolved_root, root):
        try:
            raw_rel = candidate.relative_to(base)
        except ValueError:
            continue
        raw_curr = resolved_root
        for raw_part in raw_rel.parts:
            if raw_part == "..":
                break
            raw_curr = raw_curr / raw_part
            if raw_curr.is_symlink():
                raise PathTraversalError(
                    f"Refusing to publish through symlinked path '{raw_curr}'."
                )
        break

    rel_parts = _extract_relative_parts_under_root(candidate, root, resolved_root)
    _check_no_symlink_chain(rel_parts, resolved_root)
    canonical_candidate = resolved_root.joinpath(*rel_parts)
    resolved_dest = canonical_candidate.resolve()
    if resolved_dest == resolved_root or not resolved_dest.is_relative_to(resolved_root):
        raise PathTraversalError(
            f"Publish destination '{dest}' escapes project root '{resolved_root}'."
        )
    lower_name = canonical_candidate.name.lower()
    if (
        lower_name == ".env"
        or (lower_name.startswith(".env.") and lower_name != ".env.example")
        or resolved_dest == (resolved_root / ".env").resolve()
    ):
        raise ValueError(
            f"Refusing to overwrite environment file '{canonical_candidate.name}' during vendor:publish."
        )
    return canonical_candidate


def _ensure_safe_source_file(src: Path, src_root: Path) -> None:
    if src.is_symlink():
        resolved_root = src_root.resolve()
        if not src.resolve().is_relative_to(resolved_root):
            raise PathTraversalError(
                f"Source path '{src}' is a symlink escaping '{resolved_root}'."
            )


def _ensure_no_destination_type_conflict(
    dst: Path,
    *,
    root: Path,
    expect_dir: bool,
) -> None:
    resolved_root = root.resolve()
    candidate = dst if dst.is_absolute() else (resolved_root / dst)
    try:
        rel = candidate.relative_to(resolved_root)
    except ValueError:
        return
    curr = resolved_root
    for part in rel.parts[:-1]:
        curr = curr / part
        if curr.exists() and not curr.is_dir():
            raise ValueError(
                f"Publish destination parent '{curr}' exists as a regular file."
            )
    if candidate.exists():
        if expect_dir and not candidate.is_dir():
            raise ValueError(
                f"Cannot publish directory over existing file '{candidate}'."
            )
        if not expect_dir and candidate.is_dir():
            raise ValueError(
                f"Cannot publish file over existing directory '{candidate}'."
            )


def _rollback_created_files(created_files: Sequence[Path], *, stop_root: Path) -> None:
    resolved_stop = stop_root.resolve()
    for path in reversed(created_files):
        try:
            if path.is_file() or path.is_symlink():
                path.unlink()
        except OSError:
            pass
        parent = path.parent
        while parent != resolved_stop and parent.is_relative_to(resolved_stop):
            try:
                parent.rmdir()
            except OSError:
                break
            parent = parent.parent


def _copy_file_safely(src: Path, dst: Path) -> None:
    dst.parent.mkdir(parents=True, exist_ok=True)
    if dst.is_symlink():
        raise PathTraversalError(f"Refusing to overwrite symlink '{dst}'.")
    shutil.copyfile(src, dst)


def _collect_migration_sources(entry: PublishEntry) -> tuple[list[Path], Path]:
    src = entry.source
    if src.is_symlink():
        _ensure_safe_source_file(src, src.parent)
    if src.is_file():
        if src.suffix != ".py":
            raise ValueError(f"Migration source '{src}' must be a '.py' file.")
        dest_dir = entry.destination.parent if entry.destination.suffix == ".py" else entry.destination
        return [src], dest_dir
    if src.is_dir():
        resolved_src_root = src.resolve()
        for child in sorted(src.iterdir()):
            _ensure_safe_source_file(child, resolved_src_root)
        files = [
            p
            for p in sorted(src.glob("*.py"))
            if not p.name.startswith(("_", ".")) and p.name != "__init__.py"
        ]
        return files, entry.destination
    raise FileNotFoundError(f"Publishable migration source not found: '{src}'.")


def _extract_migration_slug(stem: str) -> tuple[datetime | None, str]:
    match = _MIGRATION_TS_RE.fullmatch(stem)
    if match is None:
        return None, stem
    ts_str, slug = match.group(1), match.group(2)
    parsed = datetime.strptime(ts_str, "%Y_%m_%d_%H%M%S").replace(tzinfo=UTC)
    return parsed, slug


def _publish_migration_entry(
    entry: PublishEntry,
    *,
    project_root: Path,
    force: bool,
    existing: bool,
) -> tuple[list[Path], list[Path]]:
    sources, raw_dest_dir = _collect_migration_sources(entry)
    dest_dir = _validate_destination_containment(raw_dest_dir, project_root)

    existing_by_slug: dict[str, Path] = {}
    max_ts: datetime | None = None
    if dest_dir.is_dir():
        for cand in sorted(dest_dir.glob("*.py")):
            if cand.name.startswith(("_", ".")) or cand.name == "__init__.py":
                continue
            parsed_ts, slug = _extract_migration_slug(cand.stem)
            if parsed_ts is not None and (max_ts is None or parsed_ts > max_ts):
                max_ts = parsed_ts
            existing_by_slug.setdefault(slug, cand)

    now_ts = datetime.now(UTC).replace(microsecond=0)
    next_ts = (
        max(now_ts, max_ts + timedelta(seconds=1))
        if max_ts is not None
        else now_ts
    )

    published: list[Path] = []
    skipped: list[Path] = []
    created_new: list[Path] = []
    try:
        for src_file in sources:
            _ensure_safe_source_file(
                src_file,
                entry.source if entry.source.is_dir() else src_file.parent,
            )
            _, slug = _extract_migration_slug(src_file.stem)
            existing_target = existing_by_slug.get(slug)
            if existing_target is not None:
                safe_existing = _validate_destination_containment(existing_target, project_root)
                _ensure_no_destination_type_conflict(
                    safe_existing, root=project_root, expect_dir=False
                )
                if force or existing:
                    _copy_file_safely(src_file, safe_existing)
                    published.append(safe_existing)
                else:
                    skipped.append(safe_existing)
                continue

            if existing:
                continue

            stamped_name = f"{next_ts.strftime('%Y_%m_%d_%H%M%S')}_{slug}.py"
            next_ts += timedelta(seconds=1)
            target_file = _validate_destination_containment(dest_dir / stamped_name, project_root)
            _ensure_no_destination_type_conflict(
                target_file, root=project_root, expect_dir=False
            )
            existed_before = target_file.exists()
            _copy_file_safely(src_file, target_file)
            if not existed_before:
                created_new.append(target_file)
            existing_by_slug[slug] = target_file
            published.append(target_file)
    except OSError:
        _rollback_created_files(created_new, stop_root=project_root)
        raise

    return published, skipped


def _publish_regular_entry(
    entry: PublishEntry,
    *,
    project_root: Path,
    force: bool,
    existing: bool,
) -> tuple[list[Path], list[Path]]:
    src = entry.source
    dest = _validate_destination_containment(entry.destination, project_root)

    pairs: list[tuple[Path, Path]] = []
    if src.is_dir():
        _ensure_safe_source_file(src, src.parent)
        _ensure_no_destination_type_conflict(dest, root=project_root, expect_dir=True)
        resolved_src_root = src.resolve()
        for dirpath_str, dirnames, filenames in os.walk(src, followlinks=False):
            dirpath = Path(dirpath_str)
            kept_dirs: list[str] = []
            for dname in sorted(dirnames):
                if dname in _EXCLUDED_DIR_NAMES:
                    continue
                dcand = dirpath / dname
                _ensure_safe_source_file(dcand, resolved_src_root)
                kept_dirs.append(dname)
            dirnames[:] = kept_dirs
            for fname in sorted(filenames):
                item = dirpath / fname
                if fname in _EXCLUDED_FILE_NAMES or item.suffix in _EXCLUDED_FILE_SUFFIXES:
                    continue
                _ensure_safe_source_file(item, resolved_src_root)
                rel = item.relative_to(src)
                safe_dst = _validate_destination_containment(dest / rel, project_root)
                _ensure_no_destination_type_conflict(
                    safe_dst, root=project_root, expect_dir=False
                )
                pairs.append((item, safe_dst))
    elif src.exists() or src.is_symlink():
        _ensure_safe_source_file(src, src.parent)
        if not src.is_file():
            raise FileNotFoundError(f"Publishable source file not found: '{src}'.")
        _ensure_no_destination_type_conflict(dest, root=project_root, expect_dir=False)
        pairs.append((src, dest))
    else:
        raise FileNotFoundError(f"Publishable source path not found: '{src}'.")

    published: list[Path] = []
    skipped: list[Path] = []
    created_new: list[Path] = []
    try:
        for src_file, dst_file in pairs:
            if existing and not dst_file.exists():
                continue
            if dst_file.exists() and not (force or existing):
                skipped.append(dst_file)
                continue
            existed_before = dst_file.exists()
            _copy_file_safely(src_file, dst_file)
            if not existed_before:
                created_new.append(dst_file)
            published.append(dst_file)
    except OSError:
        _rollback_created_files(created_new, stop_root=project_root)
        raise
    return published, skipped


def publish_entries(
    entries: Sequence[PublishEntry],
    *,
    project_root: Path,
    force: bool = False,
    existing: bool = False,
) -> PublishOutcome:
    """Copy registered package assets, configs, views, translations, and migrations."""
    all_published: list[Path] = []
    all_skipped: list[Path] = []
    for entry in entries:
        if entry.is_migration:
            pub, skip = _publish_migration_entry(
                entry,
                project_root=project_root,
                force=force,
                existing=existing,
            )
        else:
            pub, skip = _publish_regular_entry(
                entry,
                project_root=project_root,
                force=force,
                existing=existing,
            )
        all_published.extend(pub)
        all_skipped.extend(skip)
    return PublishOutcome(
        published=tuple(all_published),
        skipped=tuple(all_skipped),
    )


def _clear_app_asset_caches(app: Application | None) -> None:
    if app is None:
        return
    if app.container.has(Translator):
        app.container.resolve(Translator).clear_cache()
    if app.container.has(ViewEngine):
        app.container.resolve(ViewEngine).clear_caches()


class VendorPublishCommand:
    """Console command for publishing package config, migrations, views, translations, and assets."""

    @staticmethod
    def register(
        subparsers: argparse._SubParsersAction[argparse.ArgumentParser],
    ) -> None:
        parser = subparsers.add_parser(
            "vendor:publish",
            help="Publish publishable assets from vendor packages",
        )
        parser.add_argument(
            "--app",
            default=None,
            help="Application ASGI target (defaults to main:app if present)",
        )
        parser.add_argument(
            "--provider",
            action="append",
            default=None,
            help="The service provider whose assets should be published",
        )
        parser.add_argument(
            "--tag",
            action="append",
            default=None,
            help="One or more asset group tags to publish",
        )
        parser.add_argument(
            "--all",
            action="store_true",
            default=False,
            help="Publish assets for all service providers without prompting",
        )
        parser.add_argument(
            "--existing",
            action="store_true",
            default=False,
            help="Publish and overwrite only the assets that already exist",
        )
        parser.add_argument(
            "--force",
            action="store_true",
            default=False,
            help="Overwrite any existing files",
        )
        parser.add_argument(
            "--list",
            action="store_true",
            default=False,
            help="List available publishable providers and tags",
        )
        parser.set_defaults(_handler=VendorPublishCommand.handle)

    @staticmethod
    def _prompt_selection(
        providers: Sequence[str],
        tags: Sequence[str],
    ) -> tuple[str | None, str | None, bool]:
        options: list[tuple[str, str | None, str | None, bool]] = [
            ("Publish files from all providers and tags", None, None, True)
        ]
        for prov in providers:
            options.append((f"Provider: {prov}", prov, None, False))
        for tag in tags:
            options.append((f"Tag: {tag}", None, tag, False))

        sys.stdout.write("Which provider or tag's files would you like to publish?\n")
        for idx, (label, _, _, _) in enumerate(options):
            sys.stdout.write(f"  [{idx}] {label}\n")
        raw = input("Enter choice [0]: ").strip()
        choice = 0 if not raw else int(raw)
        if choice < 0 or choice >= len(options):
            raise ValueError(f"Invalid selection index: {choice}")
        _, sel_prov, sel_tag, sel_all = options[choice]
        return sel_prov, sel_tag, sel_all

    @classmethod
    def handle(cls, args: argparse.Namespace) -> None:
        app = try_load_project_app(getattr(args, "app", None))
        registry = (
            app.package_registry if app is not None else PackageRegistry.get_active()
        )
        project_root = (
            app.project_root
            if app is not None and app.project_root is not None
            else Path.cwd()
        ).resolve()

        providers_list = registry.publishable_providers()
        tags_list = registry.publishable_groups()

        if getattr(args, "list", False):
            sys.stdout.write("Publishable providers:\n")
            for p in providers_list:
                sys.stdout.write(f"  - {p}\n")
            sys.stdout.write("Publishable tags:\n")
            for t in tags_list:
                sys.stdout.write(f"  - {t}\n")
            return

        sel_providers: list[str] = list(getattr(args, "provider", None) or ())
        sel_tags: list[str] = list(getattr(args, "tag", None) or ())
        publish_all = bool(getattr(args, "all", False))

        if not sel_providers and not sel_tags and not publish_all:
            if not providers_list and not tags_list:
                sys.stdout.write("Nothing to publish.\n")
                return
            if sys.stdin.isatty():
                try:
                    p_choice, t_choice, all_choice = cls._prompt_selection(
                        providers_list, tags_list
                    )
                except (EOFError, ValueError) as exc:
                    sys.stderr.write(f"Invalid selection: {exc}\n")
                    raise SystemExit(1) from exc
                publish_all = all_choice
                if p_choice is not None:
                    sel_providers.append(p_choice)
                if t_choice is not None:
                    sel_tags.append(t_choice)
            else:
                sys.stdout.write("Pass --tag, --provider, or --all to publish.\n")
                if providers_list:
                    sys.stdout.write(f"Providers: {', '.join(providers_list)}\n")
                if tags_list:
                    sys.stdout.write(f"Tags: {', '.join(tags_list)}\n")
                return

        selected_entries: list[PublishEntry] = []
        if publish_all:
            selected_entries = registry.entries_to_publish()
        else:
            seen_entries: list[PublishEntry] = []
            try:
                if sel_providers and sel_tags:
                    for prov in sel_providers:
                        for tag in sel_tags:
                            for entry in registry.entries_to_publish(provider=prov, group=tag):
                                if entry not in seen_entries:
                                    seen_entries.append(entry)
                elif sel_providers:
                    for prov in sel_providers:
                        for entry in registry.entries_to_publish(provider=prov):
                            if entry not in seen_entries:
                                seen_entries.append(entry)
                else:
                    for tag in sel_tags:
                        for entry in registry.entries_to_publish(group=tag):
                            if entry not in seen_entries:
                                seen_entries.append(entry)
            except ValueError as exc:
                sys.stderr.write(f"{_paint('Error:', '31')} {exc}\n")
                raise SystemExit(1) from exc
            selected_entries = seen_entries

        if not selected_entries:
            sys.stdout.write("No publishable resources matched.\n")
            return

        try:
            outcome = publish_entries(
                selected_entries,
                project_root=project_root,
                force=bool(getattr(args, "force", False)),
                existing=bool(getattr(args, "existing", False)),
            )
        except (OSError, ValueError) as exc:
            sys.stderr.write(f"{_paint('Publish failed:', '31')} {exc}\n")
            raise SystemExit(1) from exc

        _clear_app_asset_caches(app)

        for dst in outcome.published:
            rel = dst.relative_to(project_root) if dst.is_relative_to(project_root) else dst
            sys.stdout.write(f"{_paint('Published:', '32')} {rel}\n")
        for dst in outcome.skipped:
            rel = dst.relative_to(project_root) if dst.is_relative_to(project_root) else dst
            sys.stdout.write(f"{_paint('Skipped existing:', '33')} {rel}\n")
        sys.stdout.write(
            f"Publishing complete ({len(outcome.published)} published, {len(outcome.skipped)} skipped).\n"
        )


__all__ = [
    "PublishOutcome",
    "VendorPublishCommand",
    "publish_entries",
]
