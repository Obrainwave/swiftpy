from __future__ import annotations

import argparse
import asyncio
import json
import sys
from abc import ABC, abstractmethod
from collections.abc import Sequence
from importlib.metadata import EntryPoint
from pathlib import Path
from typing import Any
from unittest.mock import patch

import pytest

from swiftpy import AboutCommand, Application, Command, PackageRegistry, ServiceProvider
from swiftpy.console.cli import CLI
from swiftpy.core.packages import PROVIDER_ENTRY_POINT_GROUP, console_context
from swiftpy.testing import PackageTestCase


class _AbstractBrokenCmd(Command, ABC):
    name = "broken:abstract"

    @abstractmethod
    def extra(self) -> None: ...

    def handle(self, args: argparse.Namespace) -> int:
        return 0


class _NamelessCmd(Command):
    name = ""

    def handle(self, args: argparse.Namespace) -> int:
        return 0


class _NotACommand:
    pass


class _ConflictCmdA(Command):
    name = "dup:work"

    def handle(self, args: argparse.Namespace) -> int:
        self.info("from-A")
        return 0


class _ConflictCmdB(Command):
    name = "dup:work"

    def handle(self, args: argparse.Namespace) -> int:
        self.info("from-B")
        return 0


class _SyncRaiseCmd(Command):
    name = "err:sync"

    def handle(self, args: argparse.Namespace) -> int:
        raise RuntimeError("sync boom")


class _AsyncRaiseCmd(Command):
    name = "err:async"

    async def handle(self, args: argparse.Namespace) -> int:
        await asyncio.sleep(0)
        raise RuntimeError("async boom")


class _NonZeroExitCmd(Command):
    name = "exit:seven"

    def configure(self, parser: argparse.ArgumentParser) -> None:
        parser.add_argument("--required-flag", required=True)

    def handle(self, args: argparse.Namespace) -> int:
        return 7


class _AppBindCheckCmd(Command):
    name = "check:app"

    def handle(self, args: argparse.Namespace) -> int:
        assert self.app is not None
        self.app.config.set("checked.app_id", id(self.app))
        return 0


def test_command_validation_conflicts_argparse_exceptions_exits_and_non_console(
    tmp_path: Path,
    capsys: pytest.CaptureFixture[str],
) -> None:
    registry = PackageRegistry()

    with pytest.raises(TypeError, match="abstract"):
        registry.register_commands([_AbstractBrokenCmd])
    with pytest.raises(ValueError, match="invalid name"):
        registry.register_commands([_NamelessCmd])
    with pytest.raises(TypeError, match="Command"):
        registry.register_commands([_NotACommand])  # type: ignore[list-item]
    with pytest.raises(TypeError, match="classes"):
        registry.register_commands(["not-a-class"])  # type: ignore[list-item]

    # Executing standalone Command outside CLI console context / runner
    standalone = _AppBindCheckCmd(app=None)
    assert standalone.validate_command_name() == "check:app"
    with console_context(False), pytest.raises(RuntimeError, match="without a CLI runner"):
        standalone.call("other:cmd")

    class _Provider(ServiceProvider):
        def boot(self) -> None:
            self.commands(
                [
                    _ConflictCmdA,
                    _ConflictCmdA,  # idempotent duplicate class
                    _ConflictCmdB,  # conflicting second class sharing "dup:work"
                    _SyncRaiseCmd,
                    _AsyncRaiseCmd,
                    _NonZeroExitCmd,
                    _AppBindCheckCmd,
                ]
            )

    app = Application(
        config={},
        auto_discover_providers=False,
        project_root=tmp_path,
        providers=[_Provider],
        running_in_console=True,
    )
    app.boot()
    cli = CLI()

    # Duplicate command name deterministically registers first without crashing argparse
    assert cli.run_for_app(app, ["dup:work"]) == 0
    assert "from-A" in capsys.readouterr().out

    # Invalid CLI arguments exit cleanly with code 2 (argparse error)
    assert cli.run_for_app(app, ["exit:seven"]) == 2
    capsys.readouterr()

    # Non-zero return code propagates cleanly via run_for_app and SystemExit in CLI
    assert cli.run_for_app(app, ["exit:seven", "--required-flag", "ok"]) == 7

    # Command instance receives the exact Application instance
    assert cli.run_for_app(app, ["check:app"]) == 0
    assert app.config.get("checked.app_id") == id(app)

    # Exceptions inside sync and async commands propagate cleanly
    with pytest.raises(RuntimeError, match="sync boom"):
        cli.run_for_app(app, ["err:sync"])
    with pytest.raises(RuntimeError, match="async boom"):
        cli.run_for_app(app, ["err:async"])


def test_optimize_and_reload_multi_package_hooks_failure_stop_and_clear_missing_cache(
    tmp_path: Path,
    capsys: pytest.CaptureFixture[str],
) -> None:
    events: list[str] = []

    class _OptFirst(Command):
        name = "p1:opt"

        def handle(self, args: argparse.Namespace) -> int:
            events.append("p1:opt")
            return 0

    class _OptFail(Command):
        name = "p2:opt-fail"

        def handle(self, args: argparse.Namespace) -> int:
            events.append("p2:opt-fail")
            return 3

    class _OptThird(Command):
        name = "p3:opt"

        def handle(self, args: argparse.Namespace) -> int:
            events.append("p3:opt")
            return 0

    class _ReloadOne(Command):
        name = "p1:reload"

        def handle(self, args: argparse.Namespace) -> int:
            events.append("p1:reload")
            return 0

    class _ReloadFail(Command):
        name = "p2:reload-fail"

        def handle(self, args: argparse.Namespace) -> int:
            events.append("p2:reload-fail")
            return 5

    class _ReloadAfterFail(Command):
        name = "p3:reload"

        def handle(self, args: argparse.Namespace) -> int:
            events.append("p3:reload")
            return 0

    class _PkgOne(ServiceProvider):
        def boot(self) -> None:
            self.commands([_OptFirst, _ReloadOne])
            self.optimizes(optimize=_OptFirst, key="pkg-one")
            self.reloads([_ReloadOne], key="pkg-one")

    class _PkgTwo(ServiceProvider):
        def boot(self) -> None:
            self.commands([_OptFail, _ReloadFail])
            self.optimizes(optimize=_OptFail, key="pkg-two")
            self.reloads([_ReloadFail], key="pkg-two")

    class _PkgThree(ServiceProvider):
        def boot(self) -> None:
            self.commands([_OptThird, _ReloadAfterFail])
            self.optimizes(optimize=_OptThird, key="pkg-three")
            self.reloads([_ReloadAfterFail], key="pkg-three")

    class _HooksCase(PackageTestCase):
        running_in_console = True

        def get_package_providers(
            self, app: Application | None = None
        ) -> Sequence[type[ServiceProvider]]:
            return (_PkgOne, _PkgTwo, _PkgThree)

    tc = _HooksCase()
    try:
        app = tc.get_app()
        # optimize:clear when bootstrap/cache does NOT exist yet succeeds cleanly (0)
        assert not app.base_path("bootstrap/cache").exists()
        assert tc.run_command(["optimize:clear"]) == 0

        # Failing optimize hook stops subsequent hooks (fail-fast exit code 3)
        assert tc.run_command(["optimize"]) == 3
        assert events == ["p1:opt", "p2:opt-fail"]

        # Failing reload hook stops subsequent hooks (fail-fast exit code 5)
        events.clear()
        assert tc.run_command(["reload"]) == 5
        assert events == ["p1:reload", "p2:reload-fail"]

        # Multi-package reload & optimize succeed cleanly when middle package excluded
        events.clear()
        assert tc.run_command(["optimize", "--except", "pkg-two"]) == 0
        assert events == ["p1:opt", "p3:opt"]
    finally:
        tc.reset()
        capsys.readouterr()


@pytest.mark.asyncio
async def test_about_command_edge_cases_async_nested_secrets_filters_and_concurrency(
    tmp_path: Path,
    capsys: pytest.CaptureFixture[str],
) -> None:
    class _EdgeAboutProvider(ServiceProvider):
        def boot(self) -> None:
            # Duplicate section replaces earlier definition
            AboutCommand.add("Custom", {"Version": "old"})
            AboutCommand.add(
                "Custom",
                {
                    "Version": "2.0.0",
                    "settings": {
                        "api_key": "secret-1",
                        "client_secret": "secret-2",
                        "db_password": "secret-3",
                        "signing_token": "secret-4",
                        "pepper_salt": "secret-5",
                        "private_key": "secret-6",
                        "oauth_credential": "secret-7",
                        "auth_key": "secret-8",
                        "API Key": "secret-9",
                        "Private Key": "secret-10",
                        "Auth-Key": "secret-11",
                        "Access Key": "secret-12",
                        "Signing Key": "secret-13",
                        "DSN": "secret-14",
                        "Authorization": "Bearer xyz",
                        "Passphrase": "secret-15",
                        "Cookie": "sid=abc",
                    },
                    "credentials": {"nested_whole": "hidden"},
                    "database_url": "postgresql://admin:dbsecret@db.internal:5432/app",
                    "endpoints": [
                        {"url": "https://user:urlpass@a.test", "token": "list-secret-1"},
                        {"url": "https://b.test", "nested": {"password": "list-secret-2"}},
                    ],
                },
            )
            AboutCommand.add("EmptySection", {})

            def _failing_cb() -> dict[str, Any]:
                raise RuntimeError("section probe offline")

            async def _async_cb() -> dict[str, Any]:
                await asyncio.sleep(0)
                return {"Status": "Healthy", "access_token": "async-secret"}

            AboutCommand.add("Failing", _failing_cb)
            AboutCommand.add("AsyncHealth", _async_cb)

    app = Application(
        config={"app": {"url": "https://ops:appsecret@app.example.com"}},
        auto_discover_providers=False,
        project_root=tmp_path / "edge",
        providers=[_EdgeAboutProvider],
    )
    app.boot()
    cli = CLI()

    assert cli.run_for_app(app, ["about", "--json"]) == 0
    payload = json.loads(capsys.readouterr().out)
    assert payload["Environment"]["URL"] == "https://[REDACTED]@app.example.com"
    assert payload["Custom"]["Version"] == "2.0.0"
    assert all(v == "[REDACTED]" for v in payload["Custom"]["settings"].values())
    assert payload["Custom"]["credentials"] == "[REDACTED]"
    assert payload["Custom"]["database_url"] == "postgresql://[REDACTED]@db.internal:5432/app"
    assert payload["Custom"]["endpoints"][0]["token"] == "[REDACTED]"
    assert payload["Custom"]["endpoints"][0]["url"] == "https://[REDACTED]@a.test"
    assert "dbsecret" not in json.dumps(payload)
    assert "urlpass" not in json.dumps(payload)
    assert "appsecret" not in json.dumps(payload)
    assert payload["Custom"]["endpoints"][1]["nested"]["password"] == "[REDACTED]"
    assert payload["EmptySection"] == {}
    assert "Failed to collect: section probe offline" in payload["Failing"]["Error"]
    assert payload["AsyncHealth"] == {"Status": "Healthy", "access_token": "[REDACTED]"}

    # Multiple filters in --only
    assert cli.run_for_app(app, ["about", "--only", "Custom,AsyncHealth", "--json"]) == 0
    filtered = json.loads(capsys.readouterr().out)
    assert set(filtered.keys()) == {"Custom", "AsyncHealth"}

    # Unmatched --only section filter returns empty dict
    assert cli.run_for_app(app, ["about", "--only", "NonExistentSection", "--json"]) == 0
    assert json.loads(capsys.readouterr().out) == {}

    # Concurrent section collection isolation across two applications
    class _App1Provider(ServiceProvider):
        def boot(self) -> None:
            async def _cb() -> dict[str, Any]:
                await asyncio.sleep(0.01)
                return {"App": "One"}

            AboutCommand.add("Tag", _cb)

    class _App2Provider(ServiceProvider):
        def boot(self) -> None:
            async def _cb() -> dict[str, Any]:
                await asyncio.sleep(0.01)
                return {"App": "Two"}

            AboutCommand.add("Tag", _cb)

    app1 = Application(
        config={}, auto_discover_providers=False, project_root=tmp_path / "a1", providers=[_App1Provider]
    )
    app2 = Application(
        config={}, auto_discover_providers=False, project_root=tmp_path / "a2", providers=[_App2Provider]
    )
    app1.boot()
    app2.boot()

    s1, s2 = await asyncio.gather(
        asyncio.to_thread(AboutCommand.collect_sections, app1),
        asyncio.to_thread(AboutCommand.collect_sections, app2),
    )
    assert s1["Tag"] == {"App": "One"}
    assert s2["Tag"] == {"App": "Two"}


def test_optimize_and_cache_build_refresh_packages_json_from_live_entry_points(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
    capsys: pytest.CaptureFixture[str],
) -> None:
    proj = tmp_path / "opt_proj"
    (proj / "prompts").mkdir(parents=True)
    (proj / "main.py").write_text(
        "from swiftpy import Application\n"
        "from pathlib import Path\n"
        "app = Application(config={}, auto_discover_providers=False, project_root=Path(__file__).resolve().parent)\n",
        encoding="utf-8",
    )
    ep = EntryPoint(
        name="fresh_pkg",
        value="fresh_pkg.provider:FreshProvider",
        group=PROVIDER_ENTRY_POINT_GROUP,
    )

    def _live_eps(*, group: str) -> list[EntryPoint]:
        return [ep] if group == PROVIDER_ENTRY_POINT_GROUP else []

    try:
        monkeypatch.chdir(proj)
        # Even though main.py has auto_discover_providers=False, optimize discovers live packages!
        with patch(
            "swiftpy.core.packages.importlib.metadata.entry_points",
            side_effect=_live_eps,
        ):
            CLI().run(["optimize"])
        capsys.readouterr()
        pkg_cache = proj / "bootstrap" / "cache" / "packages.json"
        assert pkg_cache.is_file()
        data = json.loads(pkg_cache.read_text(encoding="utf-8"))
        assert [p["normalized_name"] for p in data["packages"]] == ["fresh-pkg"]

        # cache:build also writes packages.json alongside config.json and prompts.json
        pkg_cache.unlink()
        with patch(
            "swiftpy.core.packages.importlib.metadata.entry_points",
            side_effect=_live_eps,
        ):
            CLI().run(["cache:build"])
        capsys.readouterr()
        assert pkg_cache.is_file()
        rebuilt = json.loads(pkg_cache.read_text(encoding="utf-8"))
        assert [p["normalized_name"] for p in rebuilt["packages"]] == ["fresh-pkg"]
    finally:
        sys.modules.pop("main", None)
