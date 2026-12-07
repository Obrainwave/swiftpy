from __future__ import annotations

import os
import stat
from collections.abc import Sequence
from pathlib import Path
from unittest.mock import patch

import pytest

from swiftpy import (
    Application,
    Config,
    ServiceProvider,
)
from swiftpy.console.commands.vendor_publish import publish_entries
from swiftpy.core.config import ConfigurationError
from swiftpy.core.packages import PublishEntry
from swiftpy.filesystem.exceptions import PathTraversalError
from swiftpy.testing import PackageTestCase, TestClient
from swiftpy.views import ViewComponent, ViewEngine


def test_config_merge_failures_multi_package_precedence_and_deep_types(
    tmp_path: Path,
) -> None:
    missing = tmp_path / "missing.py"
    with pytest.raises(ConfigurationError, match="does not exist"):
        Config({}).merge_from_file(missing, "pkg")

    syntax_bad = tmp_path / "syntax_bad.py"
    syntax_bad.write_text("CONFIG = {broken\n", encoding="utf-8")
    with pytest.raises(ConfigurationError, match="Failed to load"):
        Config({}).merge_from_file(syntax_bad, "pkg")

    non_dict = tmp_path / "non_dict.py"
    non_dict.write_text('CONFIG = ["invalid"]\n', encoding="utf-8")
    with pytest.raises(ConfigurationError, match="CONFIG as a dict"):
        Config({}).merge_from_file(non_dict, "pkg")

    # Original module dict not mutated & conflicting types / lists handled on deep merge
    pkg1 = tmp_path / "pkg1.py"
    pkg1.write_text(
        'ORIGINAL = {"list_val": [1, 2], "nested": {"x": 1, "keep": "p1"}, "scalar_to_dict": {"a": 1}}\n'
        "CONFIG = ORIGINAL\n",
        encoding="utf-8",
    )
    pkg2 = tmp_path / "pkg2.py"
    pkg2.write_text(
        'CONFIG = {"nested": {"x": 999, "extra": "p2"}}\n',
        encoding="utf-8",
    )

    cfg = Config(
        {
            "shared": {
                "list_val": [9],
                "nested": {"x": 42},
                "scalar_to_dict": "user-scalar",
            }
        }
    )
    cfg.merge_from_file(pkg1, "shared", deep=True)
    cfg.merge_from_file(pkg2, "shared", deep=True)

    # User list & user scalar preserved without clobbering; earlier package fills gaps before later package
    assert cfg.get("shared.list_val") == [9]
    assert cfg.get("shared.scalar_to_dict") == "user-scalar"
    assert cfg.get("shared.nested") == {"x": 42, "keep": "p1", "extra": "p2"}

    # Mutating config afterwards never mutates loaded package state
    cfg.set("shared.nested.x", 12345)
    fresh_cfg = Config({})
    fresh_cfg.merge_from_file(pkg1, "shared")
    assert fresh_cfg.get("shared.nested.x") == 1


@pytest.mark.asyncio
async def test_route_resources_errors_prefixes_caching_and_multi_app_isolation(
    tmp_path: Path,
) -> None:
    missing_routes = tmp_path / "missing_routes.py"
    bad_syntax_routes = tmp_path / "bad_routes.py"
    bad_syntax_routes.write_text("def broken(:\n", encoding="utf-8")
    no_iface_routes = tmp_path / "no_iface.py"
    no_iface_routes.write_text("VALUE = 1\n", encoding="utf-8")
    good_routes = tmp_path / "good_routes.py"
    good_routes.write_text(
        """from __future__ import annotations

from swiftpy import Request, Response, Router, json_response

router = Router()


@router.get("/ping")
async def ping(request: Request) -> Response:
    return json_response({"ok": True})
""",
        encoding="utf-8",
    )

    class _ErrProvider(ServiceProvider):
        def boot(self) -> None:
            target = self.app.config.get("route_target")
            self.load_routes_from(target, prefix="pkg/")

    app_missing = Application(
        config={"route_target": missing_routes},
        auto_discover_providers=False,
        project_root=tmp_path,
        providers=[_ErrProvider],
    )
    with pytest.raises(FileNotFoundError):
        app_missing.boot()

    app_syntax = Application(
        config={"route_target": bad_syntax_routes},
        auto_discover_providers=False,
        project_root=tmp_path,
        providers=[_ErrProvider],
    )
    with pytest.raises(SyntaxError):
        app_syntax.boot()

    app_no_iface = Application(
        config={"route_target": no_iface_routes},
        auto_discover_providers=False,
        project_root=tmp_path,
        providers=[_ErrProvider],
    )
    with pytest.raises(ConfigurationError, match="must define 'router: Router'"):
        app_no_iface.boot()

    # Prefix trimming ("pkg/" -> "/pkg/ping"), duplicate route registration guard & cross-app isolation
    class _PrefixProvider(ServiceProvider):
        def boot(self) -> None:
            self.load_routes_from(good_routes, prefix="/pkg/")

    app_a = Application(
        config={}, auto_discover_providers=False, project_root=tmp_path / "a", providers=[_PrefixProvider]
    )
    app_b = Application(
        config={}, auto_discover_providers=False, project_root=tmp_path / "b"
    )
    app_a.boot()
    app_b.boot()

    async with TestClient(app_a) as client_a, TestClient(app_b) as client_b:
        (await client_a.get("/pkg/ping")).assert_ok()
        assert (await client_b.get("/pkg/ping")).status_code == 404

    # When routes_are_cached() returns True, load_routes_from() skips loading routes
    class _CachedApp(Application):
        def routes_are_cached(self) -> bool:
            return True

    cached_app = _CachedApp(
        config={}, auto_discover_providers=False, project_root=tmp_path / "c", providers=[_PrefixProvider]
    )
    cached_app.boot()
    async with TestClient(cached_app) as client_c:
        assert (await client_c.get("/pkg/ping")).status_code == 404


@pytest.mark.asyncio
async def test_view_namespace_collisions_and_multi_app_component_isolation(
    tmp_path: Path,
) -> None:
    views_p1 = tmp_path / "views_p1"
    views_p2 = tmp_path / "views_p2"
    views_p1.mkdir()
    views_p2.mkdir()
    (views_p1 / "card.html").write_text("<div>P1</div>", encoding="utf-8")
    (views_p2 / "card.html").write_text("<div>P2</div>", encoding="utf-8")
    (views_p2 / "only_p2.html").write_text("<div>ONLY_P2</div>", encoding="utf-8")

    class _CardComp(ViewComponent):
        def render(self) -> str:
            return "<card-comp />"

    class _PkgOne(ServiceProvider):
        def boot(self) -> None:
            self.load_views_from(views_p1, "shared")
            self.load_view_components_as("ui", {"badge": _CardComp})

    class _PkgTwo(ServiceProvider):
        def boot(self) -> None:
            self.load_views_from(views_p2, "shared")

    app1 = Application(
        config={}, auto_discover_providers=False, project_root=tmp_path / "app1", providers=[_PkgOne, _PkgTwo]
    )
    app2 = Application(
        config={}, auto_discover_providers=False, project_root=tmp_path / "app2"
    )
    app1.boot()
    app2.boot()

    engine1 = app1.container.resolve(ViewEngine)
    engine2 = app2.container.resolve(ViewEngine)
    assert await engine1.render("shared::card") == "<div>P1</div>"
    assert await engine1.render("shared::only_p2") == "<div>ONLY_P2</div>"
    assert "ui-badge" in engine1.components
    assert "shared" not in engine2.namespaces
    assert "ui-badge" not in engine2.components


def test_publishing_conflicts_partial_failures_source_symlinks_and_multi_provider_migrations(
    tmp_path: Path,
) -> None:
    proj_root = tmp_path / "proj"
    proj_root.mkdir()
    outside = tmp_path / "outside"
    outside.mkdir()
    (outside / "secret.txt").write_text("TOP_SECRET", encoding="utf-8")
    (outside / "sub").mkdir()
    (outside / "sub" / "nested.txt").write_text("NESTED_SECRET", encoding="utf-8")

    # 1. Source file symlink escaping package directory -> PathTraversalError
    pkg_escape_file = tmp_path / "pkg_escape_file"
    (pkg_escape_file / "public").mkdir(parents=True)
    (pkg_escape_file / "public" / "secret.txt").symlink_to(outside / "secret.txt")
    with pytest.raises(PathTraversalError, match="escaping"):
        publish_entries(
            [
                PublishEntry(
                    provider_class=ServiceProvider,
                    provider_key="p",
                    source=pkg_escape_file / "public",
                    destination=proj_root / "public" / "vendor" / "p",
                    groups=("public",),
                )
            ],
            project_root=proj_root,
        )
    assert not (proj_root / "public" / "vendor" / "p").exists()

    # 2. Source directory symlink escaping package directory -> PathTraversalError
    pkg_escape_dir = tmp_path / "pkg_escape_dir"
    (pkg_escape_dir / "public").mkdir(parents=True)
    (pkg_escape_dir / "public" / "linked_sub").symlink_to(
        outside / "sub", target_is_directory=True
    )
    with pytest.raises(PathTraversalError, match="escaping"):
        publish_entries(
            [
                PublishEntry(
                    provider_class=ServiceProvider,
                    provider_key="p",
                    source=pkg_escape_dir / "public",
                    destination=proj_root / "public" / "vendor" / "p",
                    groups=("public",),
                )
            ],
            project_root=proj_root,
        )

    # 3. Broken source symlink pointing outside -> PathTraversalError
    pkg_broken = tmp_path / "pkg_broken"
    (pkg_broken / "public").mkdir(parents=True)
    (pkg_broken / "public" / "dangling.txt").symlink_to(outside / "nonexistent.txt")
    with pytest.raises(PathTraversalError, match="escaping"):
        publish_entries(
            [
                PublishEntry(
                    provider_class=ServiceProvider,
                    provider_key="p",
                    source=pkg_broken / "public",
                    destination=proj_root / "public" / "vendor" / "p",
                    groups=("public",),
                )
            ],
            project_root=proj_root,
        )

    # 4. Destination symlink replacement attack (symlink file at destination) -> PathTraversalError
    target_cfg = proj_root / "config" / "secret_link.py"
    target_cfg.parent.mkdir(parents=True, exist_ok=True)
    target_cfg.symlink_to(outside / "secret.txt")
    legit_src = tmp_path / "legit.py"
    legit_src.write_text("CONFIG = {}\n", encoding="utf-8")
    with pytest.raises(PathTraversalError, match="symlink"):
        publish_entries(
            [
                PublishEntry(
                    provider_class=ServiceProvider,
                    provider_key="p",
                    source=legit_src,
                    destination=target_cfg,
                    groups=(),
                )
            ],
            project_root=proj_root,
            force=True,
        )

    # 5. Missing source & empty source directory
    with pytest.raises(FileNotFoundError):
        publish_entries(
            [
                PublishEntry(
                    provider_class=ServiceProvider,
                    provider_key="p",
                    source=tmp_path / "missing_src",
                    destination=proj_root / "public" / "out",
                    groups=(),
                )
            ],
            project_root=proj_root,
        )
    empty_src = tmp_path / "empty_dir"
    empty_src.mkdir()
    empty_out = publish_entries(
        [
            PublishEntry(
                provider_class=ServiceProvider,
                provider_key="p",
                source=empty_src,
                destination=proj_root / "public" / "empty_dest",
                groups=(),
            )
        ],
        project_root=proj_root,
    )
    assert empty_out.published == () and empty_out.skipped == ()

    # 6. File-vs-directory destination conflicts
    existing_file = proj_root / "config" / "occupied"
    existing_file.write_text("file", encoding="utf-8")
    src_dir = tmp_path / "src_dir"
    src_dir.mkdir()
    (src_dir / "a.txt").write_text("A", encoding="utf-8")
    (src_dir / "b.txt").write_text("B", encoding="utf-8")
    with pytest.raises(ValueError, match="existing file"):
        publish_entries(
            [
                PublishEntry(
                    provider_class=ServiceProvider,
                    provider_key="p",
                    source=src_dir,
                    destination=existing_file,
                    groups=(),
                )
            ],
            project_root=proj_root,
        )

    existing_dir = proj_root / "config" / "dir_occupied"
    existing_dir.mkdir()
    with pytest.raises(ValueError, match="existing directory"):
        publish_entries(
            [
                PublishEntry(
                    provider_class=ServiceProvider,
                    provider_key="p",
                    source=legit_src,
                    destination=existing_dir,
                    groups=(),
                )
            ],
            project_root=proj_root,
        )

    # 7. Partial failure during directory copy rolls back newly created files cleanly
    fail_dest = proj_root / "public" / "partial"
    copy_calls = 0

    def _flaky_copyfile(src_f: Path, dst_f: Path) -> None:
        nonlocal copy_calls
        copy_calls += 1
        if copy_calls == 2:
            raise OSError("disk full")
        dst_f.write_bytes(src_f.read_bytes())

    with (
        patch("swiftpy.console.commands.vendor_publish.shutil.copyfile", side_effect=_flaky_copyfile),
        pytest.raises(OSError, match="disk full"),
    ):
        publish_entries(
            [
                PublishEntry(
                    provider_class=ServiceProvider,
                    provider_key="p",
                    source=src_dir,
                    destination=fail_dest,
                    groups=(),
                )
            ],
            project_root=proj_root,
        )
    assert not (fail_dest / "a.txt").exists()
    assert not fail_dest.exists()

    # 8. --existing with mix of existing & missing destinations + --force keeping unrelated siblings
    mix_src = tmp_path / "mix_src"
    mix_src.mkdir()
    (mix_src / "one.css").write_text("new-one", encoding="utf-8")
    (mix_src / "two.css").write_text("new-two", encoding="utf-8")
    mix_dst = proj_root / "public" / "vendor" / "mix"
    mix_dst.mkdir(parents=True)
    (mix_dst / "one.css").write_text("old-one", encoding="utf-8")
    (mix_dst / "unrelated.css").write_text("keep-unrelated", encoding="utf-8")

    existing_outcome = publish_entries(
        [
            PublishEntry(
                provider_class=ServiceProvider,
                provider_key="p",
                source=mix_src,
                destination=mix_dst,
                groups=("assets",),
            )
        ],
        project_root=proj_root,
        existing=True,
    )
    assert existing_outcome.published == (mix_dst / "one.css",)
    assert (mix_dst / "one.css").read_text(encoding="utf-8") == "new-one"
    assert not (mix_dst / "two.css").exists()

    # --force publishes remaining files while preserving unrelated.css
    publish_entries(
        [
            PublishEntry(
                provider_class=ServiceProvider,
                provider_key="p",
                source=mix_src,
                destination=mix_dst,
                groups=("assets",),
            )
        ],
        project_root=proj_root,
        force=True,
    )
    assert (mix_dst / "two.css").read_text(encoding="utf-8") == "new-two"
    assert (mix_dst / "unrelated.css").read_text(encoding="utf-8") == "keep-unrelated"

    # 9. Multiple providers competing for same destination & identical migration filenames
    p_first = tmp_path / "p_first.py"
    p_second = tmp_path / "p_second.py"
    p_first.write_text('CONFIG = {"owner": "first"}\n', encoding="utf-8")
    p_second.write_text('CONFIG = {"owner": "second"}\n', encoding="utf-8")
    shared_dest = proj_root / "config" / "shared.py"
    outcome_compete = publish_entries(
        [
            PublishEntry(ServiceProvider, "p:A", p_first, shared_dest, ("g1",)),
            PublishEntry(ServiceProvider, "p:B", p_second, shared_dest, ("g2",)),
        ],
        project_root=proj_root,
    )
    assert outcome_compete.published == (shared_dest,)
    assert outcome_compete.skipped == (shared_dest,)
    assert "first" in shared_dest.read_text(encoding="utf-8")

    mig_a = tmp_path / "mig_a"
    mig_b = tmp_path / "mig_b"
    mig_a.mkdir()
    mig_b.mkdir()
    (mig_a / "2020_01_01_000001_create_items.py").write_text("# A\n", encoding="utf-8")
    (mig_b / "2020_01_01_000001_create_items.py").write_text("# B\n", encoding="utf-8")
    app_mig_dir = proj_root / "database" / "migrations"
    mig_outcome = publish_entries(
        [
            PublishEntry(ServiceProvider, "p:A", mig_a, app_mig_dir, ("mig",), is_migration=True),
            PublishEntry(ServiceProvider, "p:B", mig_b, app_mig_dir, ("mig",), is_migration=True),
        ],
        project_root=proj_root,
    )
    assert len(mig_outcome.published) == 1
    assert len(mig_outcome.skipped) == 1
    assert mig_outcome.published[0].read_text(encoding="utf-8") == "# A\n"


def test_vendor_publish_multiple_tags_flag_combines_groups(
    tmp_path: Path,
) -> None:
    src_a = tmp_path / "src_a.py"
    src_b = tmp_path / "src_b.css"
    src_c = tmp_path / "ignored.html"
    src_a.write_text("A = 1\n", encoding="utf-8")
    src_b.write_text("body{}\n", encoding="utf-8")
    src_c.write_text("<p/>\n", encoding="utf-8")

    class _MultiTagProvider(ServiceProvider):
        def boot(self) -> None:
            self.publishes({src_a: self.app.config_path("a.py")}, "tag-a")
            self.publishes({src_b: self.app.public_path("b.css")}, "tag-b")
            self.publishes({src_c: self.app.views_path("ignored.html")}, "tag-c")

    class _MultiTagCase(PackageTestCase):
        def get_package_providers(
            self, app: Application | None = None
        ) -> Sequence[type[ServiceProvider]]:
            return (_MultiTagProvider,)

    tc = _MultiTagCase()
    try:
        app = tc.get_app()
        assert tc.run_command(["vendor:publish", "--tag", "tag-a", "--tag", "tag-b"]) == 0
        assert app.config_path("a.py").is_file()
        assert app.public_path("b.css").is_file()
        assert not app.views_path("ignored.html").exists()
    finally:
        tc.reset()


@pytest.mark.asyncio
async def test_audit_hardening_config_mode_anchored_paths_env_variants_and_symlinked_root(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    # 1. Config.dump_cache writes atomically with owner-only 0o600 permissions
    cfg_cache = tmp_path / "cache" / "config.json"
    Config({"auth": {"secret": "top-secret"}}).dump_cache(cfg_cache)
    assert cfg_cache.is_file()
    if os.name == "posix":
        assert stat.S_IMODE(cfg_cache.stat().st_mode) == 0o600

    # 2. ServiceProvider relative paths anchor to app.project_root even when cwd differs,
    #    load_routes_from rejects non-.py files, and load_views_from works without _bind_application.
    proj_root = tmp_path / "anchored_app"
    other_cwd = tmp_path / "unrelated_cwd"
    (proj_root / "pkg_res" / "views").mkdir(parents=True)
    (proj_root / "views" / "vendor" / "anchorns").mkdir(parents=True)
    other_cwd.mkdir()
    (proj_root / "pkg_res" / "cfg.py").write_text('CONFIG = {"anchored": True}\n', encoding="utf-8")
    (proj_root / "pkg_res" / "not_python.txt").write_text("bad", encoding="utf-8")
    (proj_root / "pkg_res" / "views" / "box.html").write_text("<p>PKG</p>", encoding="utf-8")
    (proj_root / "views" / "vendor" / "anchorns" / "box.html").write_text(
        "<p>APP_OVERRIDE</p>", encoding="utf-8"
    )
    (proj_root / "pkg_res" / "routes.py").write_text(
        "from swiftpy import Request, Response, Router, json_response\n"
        "router = Router()\n"
        '@router.get("/anchored")\n'
        "async def anchored(request: Request) -> Response:\n"
        '    return json_response({"anchored": True})\n',
        encoding="utf-8",
    )

    class _AnchoredProvider(ServiceProvider):
        def register(self) -> None:
            self.merge_config_from("pkg_res/cfg.py", "anchored")

        def boot(self) -> None:
            self.load_routes_from("pkg_res/routes.py")

    monkeypatch.chdir(other_cwd)
    app = Application(
        config={},
        auto_discover_providers=False,
        project_root=proj_root,
        providers=[_AnchoredProvider],
    )
    app.boot()
    assert app.config.get("anchored.anchored") is True
    async with TestClient(app) as client:
        (await client.get("/anchored")).assert_ok()

    # Non-.py route file rejected with ConfigurationError
    class _ManualProvider(ServiceProvider):
        pass

    manual_prov = _ManualProvider(app.container)
    with pytest.raises(ConfigurationError, match="\\.py"):
        manual_prov.load_routes_from("pkg_res/not_python.txt")

    # Manual provider (without _bind_application) still honors vendor override paths via _try_app()
    manual_prov.load_views_from(proj_root / "pkg_res" / "views", "anchorns")
    assert await app.container.resolve(ViewEngine).render("anchorns::box") == "<p>APP_OVERRIDE</p>"

    # 3. vendor:publish blocks .env.production/.env.local while permitting .env.example
    src_file = tmp_path / "sample.env"
    src_file.write_text("KEY=val\n", encoding="utf-8")
    for blocked in (".env", ".env.production", ".env.local", ".env.staging"):
        with pytest.raises(ValueError, match="environment file"):
            publish_entries(
                [PublishEntry(ServiceProvider, "p", src_file, proj_root / blocked, ())],
                project_root=proj_root,
                force=True,
            )
    example_out = publish_entries(
        [PublishEntry(ServiceProvider, "p", src_file, proj_root / ".env.example", ())],
        project_root=proj_root,
    )
    assert example_out.published == (proj_root.resolve() / ".env.example",)

    # 4. Symlinked project root ancestor (simulating macOS /var -> /private/var) succeeds cleanly
    real_base = tmp_path / "private_var" / "proj"
    real_base.mkdir(parents=True)
    symlink_base = tmp_path / "var_link"
    symlink_base.symlink_to(tmp_path / "private_var", target_is_directory=True)
    unresolved_root = symlink_base / "proj"
    unresolved_dest = unresolved_root / "config" / "macos_safe.py"
    sym_root_out = publish_entries(
        [PublishEntry(ServiceProvider, "p", src_file, unresolved_dest, ())],
        project_root=unresolved_root,
    )
    assert sym_root_out.published == (real_base.resolve() / "config" / "macos_safe.py",)
    assert (real_base / "config" / "macos_safe.py").is_file()

    # 5. Dangling single-file migration symlink outside source root raises PathTraversalError
    outside = tmp_path / "outside_mig"
    outside.mkdir()
    pkg_migs = tmp_path / "pkg_migs"
    pkg_migs.mkdir()
    dangling_mig = pkg_migs / "2026_01_01_000000_bad.py"
    dangling_mig.symlink_to(outside / "missing_secret.py")
    with pytest.raises(PathTraversalError, match="escaping"):
        publish_entries(
            [
                PublishEntry(
                    ServiceProvider,
                    "p",
                    dangling_mig,
                    proj_root / "database" / "migrations",
                    ("mig",),
                    is_migration=True,
                )
            ],
            project_root=proj_root,
        )
