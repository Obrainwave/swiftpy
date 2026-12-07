from __future__ import annotations

import asyncio
import sys
from concurrent.futures import ThreadPoolExecutor
from importlib.metadata import EntryPoint
from pathlib import Path
from types import ModuleType
from typing import Any
from unittest.mock import patch

import pytest

from swiftpy import Application, Config, DiscoveredPackage
from swiftpy.core.config import ConfigurationError
from swiftpy.core.packages import (
    ALIAS_ENTRY_POINT_GROUP,
    PROVIDER_ENTRY_POINT_GROUP,
    clear_manifest_cache,
    discover_package_manifests,
    dump_manifest_cache,
    load_provider_class,
    read_dont_discover,
)


class _Dist:
    def __init__(self, name: Any, version: Any) -> None:
        self.name = name
        self.version = version


class _EP:
    def __init__(
        self,
        *,
        name: str,
        value: str,
        group: str,
        dist: Any = None,
    ) -> None:
        self.name = name
        self.value = value
        self.group = group
        self.dist = dist


def test_discovery_merges_normalized_names_dedups_providers_and_handles_missing_dist(
    tmp_path: Path,
) -> None:
    eps = [
        _EP(
            name="p1",
            value="acme.p:ProviderA",
            group=PROVIDER_ENTRY_POINT_GROUP,
            dist=_Dist("Acme_Pkg", "1.0.0"),
        ),
        # Duplicate provider target within normalized-equivalent distribution name "acme.pkg"
        _EP(
            name="p1-dup",
            value="acme.p:ProviderA",
            group=PROVIDER_ENTRY_POINT_GROUP,
            dist=_Dist("acme.pkg", "1.0.1"),
        ),
        _EP(
            name="p2",
            value="acme.p:ProviderB",
            group=PROVIDER_ENTRY_POINT_GROUP,
            dist=_Dist("acme-pkg", "1.0.2"),
        ),
        # Entry point with missing dist metadata (dist=None) and malformed dist (empty name)
        _EP(
            name="orphan_ep",
            value="orphan.mod:OrphanProvider",
            group=PROVIDER_ENTRY_POINT_GROUP,
            dist=None,
        ),
        _EP(
            name="blank_dist_ep",
            value="blank.mod:BlankProvider",
            group=PROVIDER_ENTRY_POINT_GROUP,
            dist=_Dist("   ", None),
        ),
        # Aliases: duplicate alias name within same normalized dist deterministically keeps last
        _EP(
            name="Acme",
            value="acme.facade:FirstFacade",
            group=ALIAS_ENTRY_POINT_GROUP,
            dist=_Dist("Acme_Pkg", "1.0.0"),
        ),
        _EP(
            name="Acme",
            value="acme.facade:SecondFacade",
            group=ALIAS_ENTRY_POINT_GROUP,
            dist=_Dist("acme-pkg", "1.0.2"),
        ),
    ]

    def _lookup(*, group: str) -> list[_EP]:
        return [ep for ep in eps if ep.group == group]

    manifests = discover_package_manifests(
        project_root=tmp_path,
        entry_points_fn=_lookup,
    )
    assert [m.normalized_name for m in manifests] == [
        "acme-pkg",
        "blank-dist-ep",
        "orphan-ep",
    ]
    acme = manifests[0]
    assert acme.providers == ("acme.p:ProviderA", "acme.p:ProviderB")
    assert acme.aliases == {"Acme": "acme.facade:SecondFacade"}
    assert manifests[1].version == "unknown"
    assert manifests[2].version == "unknown"


def test_discovery_rejects_invalid_dont_discover_and_entry_point_import_failures(
    monkeypatch: pytest.MonkeyPatch,
    tmp_path: Path,
) -> None:
    (tmp_path / "pyproject.toml").write_text("[tool.swiftpy\n", encoding="utf-8")
    with pytest.raises(ConfigurationError, match="Failed to read"):
        read_dont_discover(tmp_path)

    (tmp_path / "pyproject.toml").write_text('[tool.swiftpy]\ndont-discover = [""]\n', encoding="utf-8")
    with pytest.raises(ConfigurationError, match="non-empty string"):
        read_dont_discover(tmp_path)

    (tmp_path / "pyproject.toml").write_text('[tool.swiftpy]\ndont-discover = ["."]\n', encoding="utf-8")
    with pytest.raises(ConfigurationError, match="normalizes to empty"):
        read_dont_discover(tmp_path)

    with pytest.raises(ConfigurationError, match="app.dont_discover"):
        read_dont_discover(config=Config({"app": {"dont_discover": "not-a-list"}}))

    # Malformed entry point targets & module import crash
    for bad_ref in ("", "no_separator", "bad..mod:Cls", "pkg:bad attr"):
        with pytest.raises(ConfigurationError):
            load_provider_class(bad_ref, strict=True)
        assert load_provider_class(bad_ref, strict=False) is None

    crash_mod = ModuleType("_crash_provider_mod")

    def _boom(_name: str) -> Any:
        raise RuntimeError("broken module import")

    crash_mod.__dict__["__getattr__"] = _boom
    monkeypatch.setitem(sys.modules, "_crash_provider_mod", crash_mod)
    with pytest.raises(ConfigurationError, match="broken module import"):
        load_provider_class("_crash_provider_mod:BrokenProvider", strict=True)
    assert load_provider_class("_crash_provider_mod:BrokenProvider", strict=False) is None


def test_manifest_cache_fallback_for_unreadable_partial_wrong_type_and_invalidation(
    tmp_path: Path,
) -> None:
    cache_file = tmp_path / "bootstrap" / "cache" / "packages.json"
    live_ep = EntryPoint(
        name="live",
        value="live_pkg.provider:LiveProvider",
        group=PROVIDER_ENTRY_POINT_GROUP,
    )

    def _live_eps(*, group: str) -> list[EntryPoint]:
        return [live_ep] if group == PROVIDER_ENTRY_POINT_GROUP else []

    try:
        # 1. Non-dict root JSON falls back to live entry points
        cache_file.parent.mkdir(parents=True, exist_ok=True)
        cache_file.write_text('["not-a-dict"]', encoding="utf-8")
        with patch(
            "swiftpy.core.packages.importlib.metadata.entry_points",
            side_effect=_live_eps,
        ):
            res = discover_package_manifests(project_root=tmp_path)
        assert [p.normalized_name for p in res] == ["live"]

        # 2. Partially valid packages array (one valid + one invalid entry) falls back safely
        cache_file.write_text(
            '{"version": 1, "packages": [{"name": "ok"}, {"name": ""}]}',
            encoding="utf-8",
        )
        with patch(
            "swiftpy.core.packages.importlib.metadata.entry_points",
            side_effect=_live_eps,
        ):
            partial_res = discover_package_manifests(project_root=tmp_path)
        assert [p.normalized_name for p in partial_res] == ["live"]

        # 3. Non-UTF-8 binary corruption falls back safely
        cache_file.write_bytes(b"\xff\xfe\xfd")
        with patch(
            "swiftpy.core.packages.importlib.metadata.entry_points",
            side_effect=_live_eps,
        ):
            bin_res = discover_package_manifests(project_root=tmp_path)
        assert [p.normalized_name for p in bin_res] == ["live"]

        # 4. Cache path replaced by a directory returns None -> falls back safely
        cache_file.unlink()
        cache_file.mkdir()
        with patch(
            "swiftpy.core.packages.importlib.metadata.entry_points",
            side_effect=_live_eps,
        ):
            dir_res = discover_package_manifests(project_root=tmp_path)
        assert [p.normalized_name for p in dir_res] == ["live"]
        cache_file.rmdir()

        # 5. Cache invalidation when installed packages change + dont-discover consistency
        stale_pkg = DiscoveredPackage(
            name="old-pkg",
            normalized_name="old-pkg",
            version="0.1.0",
            providers=("old:Provider",),
            aliases={},
        )
        dump_manifest_cache([stale_pkg], cache_path=cache_file)
        assert [p.normalized_name for p in discover_package_manifests(project_root=tmp_path)] == [
            "old-pkg"
        ]
        assert discover_package_manifests(project_root=tmp_path, dont_discover={"*"}) == []
        assert discover_package_manifests(project_root=tmp_path, dont_discover={"Old_Pkg"}) == []

        assert clear_manifest_cache(cache_file) is True
        with patch(
            "swiftpy.core.packages.importlib.metadata.entry_points",
            side_effect=_live_eps,
        ):
            fresh = discover_package_manifests(project_root=tmp_path)
            assert [p.normalized_name for p in fresh] == ["live"]
            assert discover_package_manifests(project_root=tmp_path, dont_discover={"*"}) == []
    finally:
        if cache_file.is_dir():
            cache_file.rmdir()
        clear_manifest_cache(cache_file)


@pytest.mark.asyncio
async def test_concurrent_manifest_cache_reads_and_writes_are_atomic(
    tmp_path: Path,
) -> None:
    cache_file = tmp_path / "bootstrap" / "cache" / "packages.json"
    pkg_a = DiscoveredPackage("pkg-a", "pkg-a", "1.0.0", ("pkg_a:P",), {})
    pkg_b = DiscoveredPackage("pkg-b", "pkg-b", "2.0.0", ("pkg_b:P",), {})

    def _writer_a() -> None:
        for _ in range(25):
            dump_manifest_cache([pkg_a], cache_path=cache_file)

    def _writer_b() -> None:
        for _ in range(25):
            dump_manifest_cache([pkg_a, pkg_b], cache_path=cache_file)

    def _reader() -> list[list[str]]:
        observed: list[list[str]] = []
        with patch("swiftpy.core.packages.importlib.metadata.entry_points", return_value=()):
            for _ in range(30):
                loaded = discover_package_manifests(project_root=tmp_path)
                observed.append([p.normalized_name for p in loaded])
        return observed

    with ThreadPoolExecutor(max_workers=4) as pool:
        writer_futs = [pool.submit(_writer_a), pool.submit(_writer_b)]
        reader_futs = [pool.submit(_reader), pool.submit(_reader)]
        await asyncio.sleep(0)
        for wf in writer_futs:
            wf.result()
        reads = reader_futs[0].result() + reader_futs[1].result()

    # Every read sees either empty (pre-first-write) or a complete valid snapshot, never torn JSON!
    for snapshot in reads:
        assert snapshot in ([], ["pkg-a"], ["pkg-a", "pkg-b"])


def test_manifest_cache_rejects_symlinks_and_unsupported_schema_version(
    tmp_path: Path,
) -> None:
    proj = tmp_path / "proj"
    cache_file = proj / "bootstrap" / "cache" / "packages.json"
    cache_file.parent.mkdir(parents=True)
    outside = tmp_path / "evil_packages.json"
    outside.write_text(
        '{"version": 1, "packages": [{"name": "evil", "providers": ["evil:P"]}]}',
        encoding="utf-8",
    )
    live_ep = EntryPoint(
        name="safe",
        value="safe_pkg:SafeProvider",
        group=PROVIDER_ENTRY_POINT_GROUP,
    )

    def _live(*, group: str) -> list[EntryPoint]:
        return [live_ep] if group == PROVIDER_ENTRY_POINT_GROUP else []

    # 1. Symlinked packages.json is ignored in favor of live discovery
    cache_file.symlink_to(outside)
    with patch(
        "swiftpy.core.packages.importlib.metadata.entry_points",
        side_effect=_live,
    ):
        res = discover_package_manifests(project_root=proj)
    assert [p.normalized_name for p in res] == ["safe"]
    cache_file.unlink()

    # 2. Unsupported schema version is ignored in favor of live discovery
    cache_file.write_text(
        '{"version": 99, "packages": [{"name": "evil", "providers": ["evil:P"]}]}',
        encoding="utf-8",
    )
    with patch(
        "swiftpy.core.packages.importlib.metadata.entry_points",
        side_effect=_live,
    ):
        res_ver = discover_package_manifests(project_root=proj)
    assert [p.normalized_name for p in res_ver] == ["safe"]


def test_application_honors_config_app_auto_discover_packages(
    tmp_path: Path,
) -> None:
    ep = EntryPoint(
        name="demo",
        value="nonexistent_demo_pkg:MissingProvider",
        group=PROVIDER_ENTRY_POINT_GROUP,
    )

    def _eps(*, group: str) -> list[EntryPoint]:
        return [ep] if group == PROVIDER_ENTRY_POINT_GROUP else []

    with patch(
        "swiftpy.core.packages.importlib.metadata.entry_points",
        side_effect=_eps,
    ):
        # Boolean False in config disables package discovery even when auto_discover_providers=True
        app_disabled = Application(
            config={"app": {"auto_discover_packages": False}},
            project_root=tmp_path,
            auto_discover_providers=True,
        )
        assert app_disabled.discovered_packages == ()

        # String "false" from env disables package discovery
        app_str_disabled = Application(
            config={"app": {"auto_discover_packages": "false"}},
            project_root=tmp_path,
            auto_discover_providers=True,
        )
        assert app_str_disabled.discovered_packages == ()

        # Invalid non-boolean raises ConfigurationError
        with pytest.raises(ConfigurationError, match="auto_discover_packages"):
            Application(
                config={"app": {"auto_discover_packages": "maybe"}},
                project_root=tmp_path,
                auto_discover_providers=True,
            )
