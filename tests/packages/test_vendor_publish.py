from __future__ import annotations

import os
from collections.abc import Sequence
from pathlib import Path

import pytest

from swiftpy import Application, ServiceProvider
from swiftpy.console.commands.vendor_publish import publish_entries
from swiftpy.core.packages import PublishEntry
from swiftpy.filesystem.exceptions import PathTraversalError
from swiftpy.testing import PackageTestCase


class _PublishableProvider(ServiceProvider):
    def boot(self) -> None:
        pkg_root = Path(self.app.config.get("pkg.src_root"))
        self.publishes(
            {pkg_root / "config" / "courier.py": self.app.config_path("courier.py")},
            "courier-config",
        )
        self.publishes(
            {pkg_root / "public": self.app.public_path("vendor/courier")},
            "public",
        )
        self.publishes_migrations(
            {pkg_root / "database" / "migrations": self.app.database_path("migrations")},
            "courier-migrations",
        )


def _create_package_sources(pkg_root: Path) -> None:
    (pkg_root / "config").mkdir(parents=True)
    (pkg_root / "config" / "courier.py").write_text(
        'CONFIG = {"driver": "pkg"}\n', encoding="utf-8"
    )
    (pkg_root / "public" / "css").mkdir(parents=True)
    (pkg_root / "public" / "css" / "app.css").write_text("body {}", encoding="utf-8")
    (pkg_root / "public" / "__pycache__").mkdir(parents=True)
    (pkg_root / "public" / "__pycache__" / "junk.pyc").write_bytes(b"pyc")

    mig_dir = pkg_root / "database" / "migrations"
    mig_dir.mkdir(parents=True)
    (mig_dir / "2020_01_01_000001_create_courier_logs_table.py").write_text(
        "# first migration\n", encoding="utf-8"
    )
    (mig_dir / "2020_01_01_000002_add_courier_index.py").write_text(
        "# second migration\n", encoding="utf-8"
    )


class TestVendorPublishCommand(PackageTestCase):
    def setup_method(self) -> None:
        self.reset()

    def get_package_providers(
        self, app: Application | None = None
    ) -> Sequence[type[ServiceProvider]]:
        return (_PublishableProvider,)

    def define_environment(self, app: Application) -> None:
        src_root = app.base_path("_pkg_src")
        _create_package_sources(src_root)
        app.config.set("pkg.src_root", str(src_root))

    def test_publish_by_tag_force_existing_and_provider(
        self, capsys: pytest.CaptureFixture[str]
    ) -> None:
        app = self.get_app()
        # 1. List publishables
        assert self.run_command(["vendor:publish", "--list"]) == 0
        out = capsys.readouterr().out
        assert "courier-config" in out
        assert "_PublishableProvider" in out

        # 2. Publish config by tag only
        assert self.run_command(["vendor:publish", "--tag", "courier-config"]) == 0
        cfg_dest = app.config_path("courier.py")
        assert cfg_dest.is_file()
        assert "pkg" in cfg_dest.read_text(encoding="utf-8")
        assert not app.public_path("vendor/courier/css/app.css").exists()

        # 3. Modify published config; non-force skips, --force overwrites
        cfg_dest.write_text('CONFIG = {"driver": "custom"}\n', encoding="utf-8")
        assert self.run_command(["vendor:publish", "--tag", "courier-config"]) == 0
        assert "custom" in cfg_dest.read_text(encoding="utf-8")

        assert (
            self.run_command(["vendor:publish", "--tag", "courier-config", "--existing"])
            == 0
        )
        assert "pkg" in cfg_dest.read_text(encoding="utf-8")

        # 4. Publish assets by tag excludes __pycache__ and .pyc
        assert self.run_command(["vendor:publish", "--tag", "public"]) == 0
        assert app.public_path("vendor/courier/css/app.css").is_file()
        assert not app.public_path("vendor/courier/__pycache__").exists()

        # 5. Publish by short provider class name
        assert self.run_command(["vendor:publish", "--provider", "_PublishableProvider"]) == 0


def test_migration_publishing_monotonic_timestamps_and_idempotency(
    tmp_path: Path,
) -> None:
    proj_root = tmp_path / "app"
    app_migs = proj_root / "database" / "migrations"
    app_migs.mkdir(parents=True)
    # Existing app migration with a future-like timestamp (2099) so new migrations MUST sort after it!
    (app_migs / "2099_05_01_120000_create_users_table.py").write_text(
        "# app users\n", encoding="utf-8"
    )

    pkg_root = tmp_path / "pkg"
    _create_package_sources(pkg_root)

    entry = PublishEntry(
        provider_class=_PublishableProvider,
        provider_key="tests:_PublishableProvider",
        source=pkg_root / "database" / "migrations",
        destination=app_migs,
        groups=("courier-migrations",),
        is_migration=True,
    )

    first = publish_entries([entry], project_root=proj_root)
    assert len(first.published) == 2
    created_names = sorted(p.name for p in first.published)
    assert created_names[0] == "2099_05_01_120001_create_courier_logs_table.py"
    assert created_names[1] == "2099_05_01_120002_add_courier_index.py"

    # Re-running without --force is idempotent (no duplicate timestamped files)
    second = publish_entries([entry], project_root=proj_root)
    assert second.published == ()
    assert len(second.skipped) == 2

    # Updating package migration and publishing with --force updates in-place
    (pkg_root / "database" / "migrations" / "2020_01_01_000001_create_courier_logs_table.py").write_text(
        "# updated migration\n", encoding="utf-8"
    )
    third = publish_entries([entry], project_root=proj_root, force=True)
    assert len(third.published) == 2
    assert (app_migs / "2099_05_01_120001_create_courier_logs_table.py").read_text(
        encoding="utf-8"
    ) == "# updated migration\n"
    assert len(list(app_migs.glob("*.py"))) == 3


def test_vendor_publish_security_rejects_traversal_symlinks_and_dotenv(
    tmp_path: Path,
) -> None:
    proj_root = tmp_path / "app"
    proj_root.mkdir()
    outside = tmp_path / "outside"
    outside.mkdir()
    src_file = tmp_path / "src.txt"
    src_file.write_text("payload", encoding="utf-8")

    # 1. Path traversal outside project_root
    with pytest.raises(PathTraversalError):
        publish_entries(
            [
                PublishEntry(
                    provider_class=_PublishableProvider,
                    provider_key="p",
                    source=src_file,
                    destination=proj_root / ".." / "escape.txt",
                    groups=(),
                )
            ],
            project_root=proj_root,
        )

    # 2. Symlinked destination directory
    (proj_root / "linked_cfg").symlink_to(outside, target_is_directory=True)
    with pytest.raises(PathTraversalError):
        publish_entries(
            [
                PublishEntry(
                    provider_class=_PublishableProvider,
                    provider_key="p",
                    source=src_file,
                    destination=proj_root / "linked_cfg" / "leak.py",
                    groups=(),
                )
            ],
            project_root=proj_root,
        )
    assert not (outside / "leak.py").exists()

    # 3. Refuse .env overwrite
    with pytest.raises(ValueError, match="\\.env"):
        publish_entries(
            [
                PublishEntry(
                    provider_class=_PublishableProvider,
                    provider_key="p",
                    source=src_file,
                    destination=proj_root / ".env",
                    groups=(),
                )
            ],
            project_root=proj_root,
            force=True,
        )
    assert os.path.exists(proj_root)
