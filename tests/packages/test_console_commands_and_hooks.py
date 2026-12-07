from __future__ import annotations

import argparse
import json
import sys
from collections.abc import Sequence
from pathlib import Path

import pytest

from swiftpy import (
    AboutCommand,
    Application,
    Command,
    Request,
    Response,
    ServiceProvider,
    json_response,
)
from swiftpy.console.cli import CLI
from swiftpy.core.packages import console_context
from swiftpy.testing import PackageTestCase, TestClient


class _SyncPackageCommand(Command):
    name = "pkg:greet"
    description = "Greet from package"

    def configure(self, parser: argparse.ArgumentParser) -> None:
        parser.add_argument("--who", default="World")

    def handle(self, args: argparse.Namespace) -> int:
        self.info(f"Hello {args.who} console={self.app.running_in_console() if self.app else False}")
        return 0


class _AsyncPackageCommand(Command):
    name = "pkg:async-op"
    description = "Run async package work"

    async def handle(self, args: argparse.Namespace) -> int:
        self.info("async-ok")
        return 0


class _OptimizeBuildHook(Command):
    name = "pkg:opt"

    def handle(self, args: argparse.Namespace) -> int:
        self.info("optimized-pkg")
        if self.app is not None:
            marker = self.app.base_path("bootstrap/cache/pkg_opt.txt")
            marker.parent.mkdir(parents=True, exist_ok=True)
            marker.write_text("ok", encoding="utf-8")
        return 0


class _OptimizeClearHook(Command):
    name = "pkg:opt-clear"

    def handle(self, args: argparse.Namespace) -> int:
        if self.app is not None:
            marker = self.app.base_path("bootstrap/cache/pkg_opt.txt")
            if marker.is_file():
                marker.unlink()
        return 0


class _ReloadWorkerHook(Command):
    name = "pkg:reload"

    def handle(self, args: argparse.Namespace) -> int:
        if self.app is not None:
            self.app.config.set("pkg.reloaded", True)
        self.info("reloaded-pkg")
        return 0


class _ShadowBuiltinCommand(Command):
    name = "new"

    def handle(self, args: argparse.Namespace) -> int:
        return 1


class _FullHooksProvider(ServiceProvider):
    def boot(self) -> None:
        AboutCommand.add(
            "Demo Package",
            lambda: {"Version": "2.5.0", "api_secret": "should-never-leak"},
        )
        if self.app.running_in_console():
            self.commands(
                [
                    _SyncPackageCommand,
                    _AsyncPackageCommand,
                    _OptimizeBuildHook,
                    _OptimizeClearHook,
                    _ReloadWorkerHook,
                    _ShadowBuiltinCommand,
                ]
            )
            self.optimizes(
                optimize=_OptimizeBuildHook,
                clear="pkg:opt-clear",
            )
            self.reloads("pkg:reload")


class TestConsoleCommandsAndHooks(PackageTestCase):
    running_in_console = True

    def setup_method(self) -> None:
        self.reset()

    def get_package_providers(
        self, app: Application | None = None
    ) -> Sequence[type[ServiceProvider]]:
        return (_FullHooksProvider,)

    def test_running_in_console_and_custom_commands(
        self,
        capsys: pytest.CaptureFixture[str],
        monkeypatch: pytest.MonkeyPatch,
    ) -> None:
        app = self.get_app()
        assert app.running_in_console() is True

        assert self.run_command(["pkg:greet", "--who", "Ada"]) == 0
        assert "Hello Ada console=True" in capsys.readouterr().out

        assert self.run_command(["pkg:async-op"]) == 0
        assert "async-ok" in capsys.readouterr().out

        # Built-in commands cannot be shadowed by package commands: running `new`
        # executes the built-in scaffolding command (exit 0) rather than _ShadowBuiltinCommand (exit 1).
        monkeypatch.chdir(app.base_path())
        assert self.run_command(["new", "built_from_cli"]) == 0
        assert (app.base_path("built_from_cli/main.py")).is_file()

    def test_about_command_json_filtering_and_secret_redaction(
        self, capsys: pytest.CaptureFixture[str]
    ) -> None:
        app = self.get_app()
        app.config.set("app.key", "base64:SUPERSECRETKEYVALUE1234567890")
        assert self.run_command(["about", "--json"]) == 0
        payload = json.loads(capsys.readouterr().out)
        assert payload["Demo Package"]["Version"] == "2.5.0"
        assert payload["Demo Package"]["api_secret"] == "[REDACTED]"
        assert "SUPERSECRETKEYVALUE" not in json.dumps(payload)

        assert self.run_command(["about", "--only", "Demo Package"]) == 0
        text_out = capsys.readouterr().out
        assert "Demo Package" in text_out
        assert "Drivers" not in text_out

    def test_optimize_clear_and_reload_hooks(
        self, capsys: pytest.CaptureFixture[str]
    ) -> None:
        app = self.get_app()
        (app.base_path("prompts")).mkdir(parents=True, exist_ok=True)
        assert self.run_command(["optimize"]) == 0
        assert (app.base_path("bootstrap/cache/config.json")).is_file()
        assert (app.base_path("bootstrap/cache/packages.json")).is_file()
        assert (app.base_path("bootstrap/cache/pkg_opt.txt")).is_file()

        assert self.run_command(["optimize:clear"]) == 0
        assert not (app.base_path("bootstrap/cache/config.json")).exists()
        assert not (app.base_path("bootstrap/cache/packages.json")).exists()
        assert not (app.base_path("bootstrap/cache/pkg_opt.txt")).exists()

        assert self.run_command(["reload"]) == 0
        assert app.config.get("pkg.reloaded") is True
        assert "reloaded-pkg" in capsys.readouterr().out


@pytest.mark.asyncio
async def test_running_in_console_false_for_http_and_multi_app_about_isolation(
    tmp_path: Path,
) -> None:
    class AppAProvider(ServiceProvider):
        def boot(self) -> None:
            AboutCommand.add("AppASection", {"Owner": "TeamA"})

    class AppBProvider(ServiceProvider):
        def boot(self) -> None:
            AboutCommand.add("AppBSection", {"Owner": "TeamB"})

    app_a = Application(
        config={},
        auto_discover_providers=False,
        project_root=tmp_path / "a",
        providers=[AppAProvider],
    )
    app_b = Application(
        config={},
        auto_discover_providers=False,
        project_root=tmp_path / "b",
        providers=[AppBProvider],
    )

    @app_a.get("/check-console")
    async def check_console(request: Request) -> Response:
        return json_response({"console": app_a.running_in_console()})

    app_a.boot()
    app_b.boot()

    assert "AppASection" in AboutCommand.collect_sections(app_a)
    assert "AppBSection" not in AboutCommand.collect_sections(app_a)
    assert "AppBSection" in AboutCommand.collect_sections(app_b)
    assert "AppASection" not in AboutCommand.collect_sections(app_b)

    async with TestClient(app_a) as client:
        res = await client.get("/check-console")
        res.assert_ok()
        assert res.json() == {"console": False}

    with console_context(True):
        assert app_a.running_in_console() is True
    assert app_a.running_in_console() is False


def test_cli_discovers_project_package_commands_from_main_app(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
    capsys: pytest.CaptureFixture[str],
) -> None:
    proj_a = tmp_path / "proj_a"
    proj_b = tmp_path / "proj_b"
    proj_a.mkdir()
    proj_b.mkdir()
    template = """from __future__ import annotations

import argparse
from swiftpy import Application, Command, ServiceProvider


class {cls_name}(Command):
    name = "{cmd_name}"
    description = "Say hello"

    def handle(self, args: argparse.Namespace) -> int:
        self.info("{output_text}")
        return 0


class DemoProvider(ServiceProvider):
    def boot(self) -> None:
        if self.app.running_in_console():
            self.commands([{cls_name}])


app = Application(config={{}}, auto_discover_providers=False, providers=[DemoProvider])
app.boot()
"""
    (proj_a / "main.py").write_text(
        template.format(
            cls_name="AlphaPkgCmd",
            cmd_name="alpha:pkg",
            output_text="from-alpha-app",
        ),
        encoding="utf-8",
    )
    (proj_b / "main.py").write_text(
        template.format(
            cls_name="HelloPkgCmd",
            cmd_name="hello:pkg",
            output_text="from-main-app-cli",
        ),
        encoding="utf-8",
    )
    try:
        monkeypatch.chdir(proj_a)
        CLI().run(["alpha:pkg"])
        assert "from-alpha-app" in capsys.readouterr().out

        # Switch cwd without clearing sys.modules['main'] to verify stale-module eviction
        monkeypatch.chdir(proj_b)
        CLI().run(["hello:pkg"])
        assert "from-main-app-cli" in capsys.readouterr().out
    finally:
        sys.modules.pop("main", None)


def test_cli_auto_boots_unbooted_main_app_and_hook_lifespan(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
    capsys: pytest.CaptureFixture[str],
) -> None:
    proj = tmp_path / "real_app"
    proj.mkdir()
    (proj / "pkg_cfg.py").write_text('CONFIG = {"ready": True}\n', encoding="utf-8")
    # Notice: NO app.boot() in main.py — matches real `swiftpy new` apps!
    (proj / "main.py").write_text(
        """from __future__ import annotations

import argparse
from pathlib import Path
from swiftpy import AboutCommand, Application, Command, ServiceProvider

LIFESPAN_EVENTS: list[str] = []


class LifespanHookCmd(Command):
    name = "real:warm"
    needs_app_lifespan = True

    async def handle(self, args: argparse.Namespace) -> int:
        assert self.app is not None
        LIFESPAN_EVENTS.append(f"cmd:started={self.app._started}")
        self.info("lifespan-hook-ok")
        return 0


class RealPkgProvider(ServiceProvider):
    def boot(self) -> None:
        AboutCommand.add("RealPkg", {"Status": "Loaded"})
        src = self.app.base_path("pkg_cfg.py")
        self.publishes({src: self.app.config_path("real_pkg.py")}, "real-config")
        if self.app.running_in_console():
            self.commands([LifespanHookCmd])
            self.reloads([LifespanHookCmd], key="real-reload")

    async def startup(self) -> None:
        LIFESPAN_EVENTS.append("provider:startup")

    async def shutdown(self) -> None:
        LIFESPAN_EVENTS.append("provider:shutdown")


app = Application(
    config={},
    auto_discover_providers=False,
    project_root=Path(__file__).resolve().parent,
    providers=[RealPkgProvider],
)
""",
        encoding="utf-8",
    )
    try:
        monkeypatch.chdir(proj)
        # 1. Custom package command works without manual app.boot()
        CLI().run(["real:warm"])
        assert "lifespan-hook-ok" in capsys.readouterr().out

        # 2. vendor:publish sees publishables registered in boot()
        CLI().run(["vendor:publish", "--tag", "real-config"])
        assert (proj / "config" / "real_pkg.py").is_file()
        capsys.readouterr()

        # 3. about sees sections registered in boot()
        CLI().run(["about", "--json"])
        about_data = json.loads(capsys.readouterr().out)
        assert about_data["RealPkg"] == {"Status": "Loaded"}

        # 4. reload hook honors needs_app_lifespan=True (startup -> cmd -> shutdown)
        main_mod = sys.modules["main"]
        main_mod.LIFESPAN_EVENTS.clear()
        CLI().run(["reload"])
        capsys.readouterr()
        assert main_mod.LIFESPAN_EVENTS == [
            "provider:startup",
            "cmd:started=True",
            "provider:shutdown",
        ]
    finally:
        sys.modules.pop("main", None)
