from __future__ import annotations

import os
import subprocess
import sys
from pathlib import Path
from typing import Any

import pytest

from swiftpy import (
    Application,
    app_path,
    base_path,
    config_path,
    database_path,
    helpers,
    lang_path,
    public_path,
    resource_path,
    storage_path,
    views_path,
)
from swiftpy.core import container as container_module
from swiftpy.core.container import Container, bind_container
from swiftpy.filesystem.exceptions import PathTraversalError
from swiftpy.helpers import helper as helper_module
from swiftpy.helpers import paths as paths_module


class _BytesPathLike:
    def __fspath__(self) -> bytes:
        return b"sub/file.txt"


def test_path_helper_exports_identity() -> None:
    assert base_path is paths_module.base_path
    assert app_path is paths_module.app_path
    assert config_path is paths_module.config_path
    assert database_path is paths_module.database_path
    assert storage_path is paths_module.storage_path
    assert public_path is paths_module.public_path
    assert resource_path is paths_module.resource_path
    assert lang_path is paths_module.lang_path
    assert views_path is paths_module.views_path

    assert helpers.base_path is paths_module.base_path
    assert helpers.app_path is paths_module.app_path
    assert helpers.config_path is paths_module.config_path
    assert helpers.database_path is paths_module.database_path
    assert helpers.storage_path is paths_module.storage_path
    assert helpers.public_path is paths_module.public_path
    assert helpers.resource_path is paths_module.resource_path
    assert helpers.lang_path is paths_module.lang_path
    assert helpers.views_path is paths_module.views_path

    assert helper_module.base_path is paths_module.base_path
    assert helper_module.app_path is paths_module.app_path
    assert helper_module.config_path is paths_module.config_path
    assert helper_module.database_path is paths_module.database_path
    assert helper_module.storage_path is paths_module.storage_path
    assert helper_module.public_path is paths_module.public_path
    assert helper_module.resource_path is paths_module.resource_path
    assert helper_module.lang_path is paths_module.lang_path
    assert helper_module.views_path is paths_module.views_path


def test_path_helpers_use_application_project_root(tmp_path: Path) -> None:
    root = (tmp_path / "nonexistent_app_root").resolve()
    Application(auto_discover_providers=False, project_root=root)

    assert base_path() == root
    assert base_path("") == root
    assert base_path(".") == root
    assert base_path(".env") == root / ".env"
    assert base_path(Path("routes/api.py")) == root / "routes" / "api.py"

    assert app_path() == root / "app"
    assert app_path("http/controllers/user_controller.py") == (
        root / "app" / "http" / "controllers" / "user_controller.py"
    )
    assert config_path() == root / "config"
    assert config_path("app.py") == root / "config" / "app.py"
    assert database_path() == root / "database"
    assert database_path("seeders/database_seeder.py") == (
        root / "database" / "seeders" / "database_seeder.py"
    )
    assert storage_path() == root / "storage"
    assert storage_path("app/file.txt") == root / "storage" / "app" / "file.txt"
    assert public_path() == root / "public"
    assert public_path("vendor/courier") == root / "public" / "vendor" / "courier"
    assert resource_path() == root / "resources"
    assert resource_path("views/vendor/courier") == root / "resources" / "views" / "vendor" / "courier"
    assert lang_path() == root / "lang"
    assert lang_path("vendor/courier") == root / "lang" / "vendor" / "courier"
    assert views_path() == root / "views"
    assert views_path("vendor/courier") == root / "views" / "vendor" / "courier"


def test_path_helpers_cwd_fallback_when_no_project_root_or_no_container(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    monkeypatch.chdir(tmp_path)

    # 1. Application with project_root=None falls back to Path.cwd()
    Application(auto_discover_providers=False, project_root=None)
    assert base_path() == tmp_path
    assert app_path("models/user.py") == tmp_path / "app" / "models" / "user.py"

    # 2. Container without Application singleton falls back to Path.cwd()
    with bind_container(Container()):
        assert base_path() == tmp_path
        assert storage_path("logs") == tmp_path / "storage" / "logs"

    # 3. Unbootstrapped container (RuntimeError from get_container) falls back to Path.cwd()
    monkeypatch.setattr(container_module, "_container_fallback", None)
    token = container_module._container_var.set(None)
    try:
        assert base_path() == tmp_path
        assert config_path("app.py") == tmp_path / "config" / "app.py"
    finally:
        container_module._container_var.reset(token)


def test_path_helpers_normalize_absolute_and_backslash_and_reject_traversal(
    tmp_path: Path,
) -> None:
    root = tmp_path.resolve()
    Application(auto_discover_providers=False, project_root=root)

    # Leading slash / absolute path stays contained inside root (does not replace root)
    assert base_path("/etc/passwd") == root / "etc" / "passwd"
    assert app_path(Path("/http/controllers")) == root / "app" / "http" / "controllers"
    assert base_path("/") == root
    assert storage_path("logs\\swiftpy.log") == root / "storage" / "logs" / "swiftpy.log"

    for bad in (
        "../secret.txt",
        "docs/../../etc/passwd",
        "..\\secret.txt",
        "%2e%2e/etc/passwd",
        "%252e%252e/secret.txt",
        "app/file\x00.py",
        "C:\\Windows\\System32",
        "D:/files/data.csv",
    ):
        with pytest.raises(PathTraversalError):
            base_path(bad)
        with pytest.raises(PathTraversalError):
            app_path(bad)


def test_path_helpers_reject_non_path_types(tmp_path: Path) -> None:
    Application(auto_discover_providers=False, project_root=tmp_path)

    bad_inputs: tuple[Any, ...] = (None, 123, True, b"app/file.py", _BytesPathLike())
    for bad in bad_inputs:
        with pytest.raises(TypeError):
            base_path(bad)


def test_path_helpers_no_circular_imports_in_either_order() -> None:
    for snippet in (
        (
            "import swiftpy.helpers.paths; "
            "import swiftpy.helpers.helper; "
            "import swiftpy.core.application; "
            "assert swiftpy.helpers.paths.base_path().is_absolute()"
        ),
        (
            "import swiftpy.core.application; "
            "import swiftpy.helpers.helper; "
            "import swiftpy.helpers.paths; "
            "assert swiftpy.helpers.paths.app_path().name == 'app'"
        ),
        (
            "import config.app; "
            "from swiftpy import Application, base_path; "
            "assert base_path().is_absolute()"
        ),
    ):
        res = subprocess.run(
            [sys.executable, "-c", snippet],
            cwd=os.getcwd(),
            check=True,
            capture_output=True,
            text=True,
        )
        assert res.returncode == 0


def test_path_helpers_multi_app_isolation_and_lexical_symlink_contract(
    tmp_path: Path,
) -> None:
    root_a = (tmp_path / "app_a").resolve()
    root_b = (tmp_path / "app_b").resolve()
    root_a.mkdir()
    outside = (tmp_path / "outside").resolve()
    outside.mkdir()
    (root_a / "linked_dir").symlink_to(outside, target_is_directory=True)

    app_a = Application(auto_discover_providers=False, project_root=root_a)
    app_b = Application(auto_discover_providers=False, project_root=root_b)

    with bind_container(app_a.container):
        assert base_path() == root_a
        assert app_path("models") == root_a / "app" / "models"
        # Path helpers are strictly lexical (no I/O or symlink following)
        assert base_path("linked_dir/note.txt") == root_a / "linked_dir" / "note.txt"

    with bind_container(app_b.container):
        assert base_path() == root_b
        assert config_path("app.py") == root_b / "config" / "app.py"
        assert database_path("migrations") == root_b / "database" / "migrations"
        assert storage_path("logs") == root_b / "storage" / "logs"
        # Legitimate filenames containing '..' (not traversal segments) are allowed
        assert storage_path("reports/2025..2026.csv") == root_b / "storage" / "reports" / "2025..2026.csv"
