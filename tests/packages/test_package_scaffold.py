from __future__ import annotations

import ast
import importlib.util
import json
import os
import shutil
import subprocess
import sys
import tomllib
from pathlib import Path
from unittest.mock import patch

import pytest

from swiftpy.console.cli import CLI
from swiftpy.core.packages import PROVIDER_ENTRY_POINT_GROUP


def test_swiftpy_package_scaffold_with_all_features_and_security(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    monkeypatch.chdir(tmp_path)
    cli = CLI()
    cli.run(["package", "swiftpy-courier", "--vendor", "Jane Doe", "--with-all"])

    pkg_dir = tmp_path / "swiftpy-courier"
    assert pkg_dir.is_dir()

    pyproject = tomllib.loads((pkg_dir / "pyproject.toml").read_text(encoding="utf-8"))
    assert pyproject["project"]["name"] == "swiftpy-courier"
    assert "swiftpy-framework>=0.5.2" in pyproject["project"]["dependencies"]
    assert pyproject["project"]["entry-points"]["swiftpy.providers"] == {
        "swiftpy_courier": "swiftpy_courier.service_provider:SwiftpyCourierServiceProvider"
    }
    assert pyproject["project"]["entry-points"]["swiftpy.aliases"] == {
        "SwiftpyCourier": "swiftpy_courier.facade:SwiftpyCourier"
    }
    assert (pkg_dir / "src" / "swiftpy_courier" / "py.typed").is_file()
    assert (pkg_dir / "workbench" / "main.py").is_file()
    assert (pkg_dir / "tests" / "test_package.py").is_file()

    # Every generated Python file must parse cleanly
    for py_file in pkg_dir.rglob("*.py"):
        ast.parse(py_file.read_text(encoding="utf-8"), filename=str(py_file))

    # Load generated ServiceProvider & TestCase dynamically and run basic smoke assertions
    src_path = str((pkg_dir / "src").resolve())
    monkeypatch.syspath_prepend(src_path)
    spec = importlib.util.spec_from_file_location(
        "_gen_test_package", pkg_dir / "tests" / "test_package.py"
    )
    assert spec is not None and spec.loader is not None
    mod = importlib.util.module_from_spec(spec)
    sys.modules["_gen_test_package"] = mod
    try:
        spec.loader.exec_module(mod)
        tc = mod.TestSwiftpyCourierPackage()
        tc.test_provider_registered()
        tc.test_default_config_merged()
        tc.test_facade_resolves_service()
        tc.test_package_translations_loaded()
        tc.test_package_command_registered()
    finally:
        sys.modules.pop("_gen_test_package", None)
        for name in list(sys.modules):
            if name == "swiftpy_courier" or name.startswith("swiftpy_courier."):
                sys.modules.pop(name, None)

    # Non-empty directory without --force must fail
    with pytest.raises(SystemExit, match="already exists"):
        cli.run(["package", "swiftpy-courier"])

    # Invalid name / traversal must fail
    for bad in ("../evil", "pkg/sub", "123bad"):
        with pytest.raises(SystemExit):
            cli.run(["package", bad])

    # --force updates package files without deleting unrelated user files
    unrelated = pkg_dir / "NOTES.txt"
    unrelated.write_text("keep-me\n", encoding="utf-8")
    (pkg_dir / "README.md").write_text("stale readme\n", encoding="utf-8")
    cli.run(["package", "swiftpy-courier", "--vendor", "Updated Author", "--with-all", "--force"])
    assert unrelated.read_text(encoding="utf-8") == "keep-me\n"
    assert "SwiftpyCourierServiceProvider" in (pkg_dir / "README.md").read_text(encoding="utf-8")

    # Symlink target must be rejected even with --force
    outside = tmp_path / "outside"
    outside.mkdir()
    (tmp_path / "linked-pkg").symlink_to(outside, target_is_directory=True)
    with pytest.raises(SystemExit, match="symlink"):
        cli.run(["package", "linked-pkg", "--force"])
    assert list(outside.iterdir()) == []


def test_generated_package_pytest_wheel_build_install_and_live_discovery(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    monkeypatch.chdir(tmp_path)
    CLI().run(["package", "swiftpy-courier", "--vendor", "Jane Doe", "--with-all"])
    pkg_dir = tmp_path / "swiftpy-courier"

    # 1. Generated package passes ruff check cleanly and pytest runs all 7 tests
    ruff_bin = Path(sys.executable).parent / "ruff"
    if ruff_bin.is_file():
        ruff_proc = subprocess.run(
            [str(ruff_bin), "check", "."],
            cwd=pkg_dir,
            capture_output=True,
            text=True,
            check=False,
        )
        assert ruff_proc.returncode == 0, ruff_proc.stdout + ruff_proc.stderr

    pytest_proc = subprocess.run(
        [sys.executable, "-m", "pytest", "-o", "cache_dir=/tmp/ptc", "-q"],
        cwd=pkg_dir,
        capture_output=True,
        text=True,
        check=False,
    )
    assert pytest_proc.returncode == 0, pytest_proc.stdout + pytest_proc.stderr
    assert "7 passed" in pytest_proc.stdout

    # 2. Build a real wheel from the generated package
    uv_bin = shutil.which("uv")
    if uv_bin is None:
        pytest.skip("uv binary is not available on PATH for wheel build smoke test")
    build_proc = subprocess.run(
        [uv_bin, "build", "--offline", "--wheel", str(pkg_dir)],
        capture_output=True,
        text=True,
        check=False,
    )
    if build_proc.returncode != 0:
        build_proc = subprocess.run(
            [uv_bin, "build", "--wheel", str(pkg_dir)],
            capture_output=True,
            text=True,
            check=False,
        )
    assert build_proc.returncode == 0, build_proc.stdout + build_proc.stderr
    wheels = list((pkg_dir / "dist").glob("swiftpy_courier-*.whl"))
    assert len(wheels) == 1

    # 3. Install built wheel into an isolated site directory without source PYTHONPATH
    installed_site = tmp_path / "installed_site"
    installed_site.mkdir()
    install_proc = subprocess.run(
        [
            uv_bin,
            "pip",
            "install",
            "--offline",
            "--no-deps",
            "--target",
            str(installed_site),
            str(wheels[0]),
        ],
        capture_output=True,
        text=True,
        check=False,
    )
    assert install_proc.returncode == 0, install_proc.stdout + install_proc.stderr

    # 4. Boot an unrelated consumer app in a clean subprocess discovering the wheel via importlib.metadata
    consumer_app = tmp_path / "consumer_app"
    consumer_app.mkdir()
    verify_script = """import importlib.metadata
import os
from pathlib import Path
from swiftpy import Application, trans
from swiftpy.core.container import bind_container

providers = [ep for ep in importlib.metadata.entry_points(group="swiftpy.providers") if ep.name == "swiftpy_courier"]
aliases = [ep for ep in importlib.metadata.entry_points(group="swiftpy.aliases") if ep.name == "SwiftpyCourier"]
assert len(providers) == 1, providers
assert len(aliases) == 1, aliases

app = Application(project_root=Path(os.getcwd()), auto_discover_providers=True)
app.boot()
assert any(pkg.normalized_name == "swiftpy-courier" for pkg in app.discovered_packages)
facade_cls = app.resolve_alias("SwiftpyCourier")
assert facade_cls.version() == "0.1.0"
assert app.config.get("swiftpy_courier.enabled") is True
with bind_container(app.container):
    assert trans("swiftpy_courier::messages.welcome") == "Welcome to swiftpy-courier!"
print("WHEEL_DISCOVERY_OK")
"""
    repo_root = Path(__file__).resolve().parents[2]
    clean_env = {
        **os.environ,
        "PYTHONPATH": f"{installed_site}{os.pathsep}{repo_root}",
    }
    check_proc = subprocess.run(
        [sys.executable, "-c", verify_script],
        cwd=consumer_app,
        env=clean_env,
        capture_output=True,
        text=True,
        check=False,
    )
    assert check_proc.returncode == 0, check_proc.stdout + check_proc.stderr
    assert "WHEEL_DISCOVERY_OK" in check_proc.stdout


def test_package_discover_command_writes_packages_json(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
    capsys: pytest.CaptureFixture[str],
) -> None:
    monkeypatch.chdir(tmp_path)
    cache_file = tmp_path / "bootstrap" / "cache" / "packages.json"

    with patch("swiftpy.core.packages.importlib.metadata.entry_points", return_value=()):
        CLI().run(["package:discover"])
    empty_out = capsys.readouterr().out
    assert "No SwiftPY packages discovered." in empty_out
    assert cache_file.is_file()
    data = json.loads(cache_file.read_text(encoding="utf-8"))
    assert data == {"version": 1, "packages": []}

    class _FakeDist:
        def __init__(self, name: str, version: str) -> None:
            self.name = name
            self.version = version

    class _FakeEp:
        def __init__(self, name: str, value: str, group: str, dist: _FakeDist) -> None:
            self.name = name
            self.value = value
            self.group = group
            self.dist = dist

    eps_v1 = [
        _FakeEp("alpha", "alpha.provider:AlphaProvider", PROVIDER_ENTRY_POINT_GROUP, _FakeDist("alpha-pkg", "1.0.0")),
        _FakeEp("beta", "beta.provider:BetaProvider", PROVIDER_ENTRY_POINT_GROUP, _FakeDist("beta-pkg", "2.0.0")),
    ]

    def _eps_v1(*, group: str) -> list[_FakeEp]:
        return eps_v1 if group == PROVIDER_ENTRY_POINT_GROUP else []

    with patch(
        "swiftpy.core.packages.importlib.metadata.entry_points",
        side_effect=_eps_v1,
    ):
        CLI().run(["package:discover"])
    pop_out = capsys.readouterr().out
    assert "Discovered Package: alpha-pkg (1.0.0)" in pop_out
    assert "Discovered Package: beta-pkg (2.0.0)" in pop_out

    # Repeated run after removing beta-pkg & adding dont-discover updates cache accurately
    (tmp_path / "pyproject.toml").write_text(
        '[tool.swiftpy]\ndont-discover = ["alpha-pkg"]\n',
        encoding="utf-8",
    )
    eps_v2 = [
        _FakeEp("alpha", "alpha.provider:AlphaProvider", PROVIDER_ENTRY_POINT_GROUP, _FakeDist("alpha-pkg", "1.0.0")),
        _FakeEp("gamma", "gamma.provider:GammaProvider", PROVIDER_ENTRY_POINT_GROUP, _FakeDist("gamma-pkg", "3.1.0")),
    ]

    def _eps_v2(*, group: str) -> list[_FakeEp]:
        return eps_v2 if group == PROVIDER_ENTRY_POINT_GROUP else []

    with patch(
        "swiftpy.core.packages.importlib.metadata.entry_points",
        side_effect=_eps_v2,
    ):
        CLI().run(["package:discover"])
    capsys.readouterr()
    refreshed = json.loads(cache_file.read_text(encoding="utf-8"))
    assert [p["normalized_name"] for p in refreshed["packages"]] == ["gamma-pkg"]
    assert refreshed["packages"][0]["version"] == "3.1.0"
