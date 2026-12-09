from __future__ import annotations

import asyncio
import io
import stat
from pathlib import Path
from typing import Any

import httpx
import pytest
from PIL import Image as PILImage

import swiftpy.images._storage_bridge as storage_bridge_mod
import swiftpy.images.drivers.pillow as pillow_driver_mod
from swiftpy import (
    Application,
    EventDispatcher,
    FilesystemManager,
    Image,
    ImageDependencyError,
    ImageManager,
    ImageSecurityError,
    LocalStorageDriver,
    S3StorageDriver,
    Storage,
    TestClient,
    json_response,
)
from swiftpy.core.config import ConfigurationError
from swiftpy.filesystem.events import FileUploaded
from swiftpy.filesystem.exceptions import DiskNotFoundError, PathTraversalError
from tests.images.conftest import create_storage_app, make_jpeg, make_solid_png


async def test_store_variants_permissions_events_and_processed_extension(
    tmp_path: Path,
) -> None:
    app = create_storage_app(tmp_path)
    events: list[FileUploaded] = []
    dispatcher = app.container.resolve(EventDispatcher)

    def _record_upload(payload: FileUploaded) -> None:
        events.append(payload)

    dispatcher.listen(FileUploaded.EVENT_NAME, _record_upload)

    img = Image.from_bytes(make_jpeg(80, 80)).cover(32, 32).to_webp().quality(80)

    # 1. store() uses processed extension (.webp) and default disk (local)
    stored_default = await img.store(path="avatars")
    assert isinstance(stored_default, str)
    assert stored_default.startswith("avatars/")
    assert stored_default.endswith(".webp")
    assert await Storage.exists(stored_default)

    # 2. store_as() writes explicit name onto specified disk
    stored_named = await img.to_jpg().store_as(
        path="avatars", name="avatar.jpg", disk="public"
    )
    assert stored_named == "avatars/avatar.jpg"
    assert await Storage.disk("public").exists("avatars/avatar.jpg")

    # 3. store_publicly() and store_publicly_as() set public permissions (0o644)
    stored_pub = await img.store_publicly(path="avatars", disk="local")
    assert isinstance(stored_pub, str)
    assert stored_pub.endswith(".webp")
    pub_file = tmp_path / "storage" / "private" / stored_pub
    assert (pub_file.stat().st_mode & 0o777) == 0o644
    assert (stat.S_IMODE(pub_file.stat().st_mode) & stat.S_IROTH) != 0

    stored_pub_as = await img.store_publicly_as(
        path="avatars", name="avatar.webp", disk="public"
    )
    assert stored_pub_as == "avatars/avatar.webp"
    assert len(events) == 4
    assert events[-1].path == "avatars/avatar.webp"
    assert events[-1].disk == "public"


async def test_store_collisions_overwrites_nested_dirs_and_failure_cleanup(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    app = create_storage_app(tmp_path)
    events: list[FileUploaded] = []
    dispatcher = app.container.resolve(EventDispatcher)

    def _record_upload(payload: FileUploaded) -> None:
        events.append(payload)

    dispatcher.listen(FileUploaded.EVENT_NAME, _record_upload)

    img_a = Image.from_bytes(make_solid_png(40, 20, (200, 10, 10, 255))).to_webp()
    img_b = Image.from_bytes(make_solid_png(12, 18, (10, 200, 10, 255))).to_webp()

    # 1. Repeated store() calls generate distinct unpredictable names in nested path
    first_path = await img_a.store("avatars/2026/12", disk="public")
    second_path = await img_a.store("avatars/2026/12", disk="public")
    assert isinstance(first_path, str) and isinstance(second_path, str)
    assert first_path != second_path
    assert first_path.startswith("avatars/2026/12/") and first_path.endswith(".webp")
    raw_stored = await Storage.disk("public").get(first_path)
    with PILImage.open(io.BytesIO(raw_stored)) as reopened:
        assert reopened.format == "WEBP"
        assert reopened.size == (40, 20)

    # 2. store_as() overwrites existing filename cleanly
    await img_a.store_as("avatars", "replaced.webp", disk="public")
    await img_b.store_as("avatars", "replaced.webp", disk="public")
    reloaded = Image.from_storage("avatars/replaced.webp", disk="public")
    assert await reloaded.dimensions() == (12, 18)

    event_count_before_fail = len(events)

    # 3. Operational I/O write failure leaves NO partial/temp file and emits NO event
    async def _failing_write(
        self: LocalStorageDriver,
        path: str,
        content: bytes | str,
        visibility: object = None,
    ) -> int:
        raise OSError("simulated disk write failure")

    monkeypatch.setattr(LocalStorageDriver, "write", _failing_write)
    failed = await img_a.store_as("avatars", "failed.webp", disk="public")
    assert failed is False
    assert not await Storage.disk("public").exists("avatars/failed.webp")
    assert len(events) == event_count_before_fail
    avatars_dir = tmp_path / "storage" / "public" / "avatars"
    assert not any(p.name.startswith(".tmp-") for p in avatars_dir.iterdir())


async def test_store_returns_false_on_write_failure_while_raising_on_invalid_inputs(
    tmp_path: Path,
) -> None:
    create_storage_app(
        tmp_path,
        extra_disks={
            "readonly": {
                "driver": "local",
                "root": str(tmp_path / "readonly"),
                "read_only": True,
            }
        },
    )
    img = Image.from_bytes(make_solid_png(16, 16))

    # Read-only / operational write failures return False cleanly
    result = await img.store("avatars", disk="readonly")
    assert result is False

    result_as = await img.store_publicly_as("avatars", "pic.png", disk="readonly")
    assert result_as is False

    # Security / invalid disk errors still propagate
    with pytest.raises(PathTraversalError):
        await img.store("../escape")

    with pytest.raises(PathTraversalError):
        await img.store_as("avatars", "../escape.png")

    with pytest.raises(DiskNotFoundError):
        await img.store("avatars", disk="nonexistent_disk")

    with pytest.raises(ValueError, match="visibility"):
        await img.store("avatars", visibility="invalid")

    # Reload resilience: clearing bridge state re-registers even when manager is already imported
    storage_bridge_mod._TOOLS = None
    assert storage_bridge_mod.public_visibility_value() == "public"


async def test_store_publicly_sets_s3_public_read_acl(tmp_path: Path) -> None:
    captured_headers: list[dict[str, str]] = []

    def _s3_handler(request: httpx.Request) -> httpx.Response:
        captured_headers.append(dict(request.headers))
        return httpx.Response(200)

    client = httpx.AsyncClient(transport=httpx.MockTransport(_s3_handler))
    try:
        s3 = S3StorageDriver(
            bucket="assets",
            access_key="AKIA",
            secret_key="SECRET",
            region="us-east-1",
            client=client,
        )
        create_storage_app(tmp_path, extra_disks={"s3": {"driver": "mock_s3"}})

        def _s3_factory(_cfg: dict[str, Any]) -> S3StorageDriver:
            return s3

        Storage.extend("mock_s3", _s3_factory)

        stored = await (
            Image.from_bytes(make_solid_png(20, 20))
            .to_webp()
            .store_publicly_as("avatars", "hero.webp", disk="s3")
        )
        assert stored == "avatars/hero.webp"
        assert len(captured_headers) == 1
        assert captured_headers[0].get("x-amz-acl") == "public-read"
        assert captured_headers[0].get("content-type") == "image/webp"
    finally:
        await client.aclose()


async def test_multi_application_image_manager_isolation(tmp_path: Path) -> None:
    small_noisy = PILImage.effect_noise((20, 20), 40.0).convert("RGB")
    small_buf = io.BytesIO()
    small_noisy.save(small_buf, format="PNG")
    small_noisy.close()
    small_bytes = small_buf.getvalue()
    large_bytes = make_solid_png(48, 48)

    def _make_isolated_app(
        sub: str, *, max_pixels: int, default_quality: int
    ) -> Application:
        root = tmp_path / sub
        disk_root = root / "storage"
        disk_root.mkdir(parents=True, exist_ok=True)
        cfg = {
            "images": {
                "max_pixels": max_pixels,
                "default_quality": default_quality,
            },
            "filesystems": {
                "default": "local",
                "disks": {"local": {"driver": "local", "root": str(disk_root)}},
            },
        }
        application = Application(
            config=cfg,
            auto_discover_providers=False,
            project_root=root,
        )
        application.container.instance(
            FilesystemManager, FilesystemManager(application.config)
        )
        return application

    app_a = _make_isolated_app("a", max_pixels=500, default_quality=15)
    app_b = _make_isolated_app("b", max_pixels=100_000, default_quality=95)

    for application in (app_a, app_b):

        @application.post("/process")
        async def _handle() -> object:
            small_out = await Image.from_bytes(small_bytes).to_webp().to_bytes()
            stored = await Image.from_bytes(small_bytes).to_webp().store("out")
            large_blocked = False
            try:
                await Image.from_bytes(large_bytes).to_bytes()  # 48x48 = 2304 px
            except ImageSecurityError:
                large_blocked = True
            return json_response(
                {
                    "small_len": len(small_out),
                    "large_blocked": large_blocked,
                    "stored": stored,
                }
            )

    mgr_a = app_a.container.resolve(ImageManager)
    mgr_b = app_b.container.resolve(ImageManager)
    assert mgr_a is not mgr_b

    client_a = TestClient(app_a)
    client_b = TestClient(app_b)
    res_a, res_b = await asyncio.gather(
        client_a.post("/process"),
        client_b.post("/process"),
    )
    assert res_a.status_code == 200 and res_b.status_code == 200
    body_a = res_a.json()
    body_b = res_b.json()

    assert body_a["large_blocked"] is True
    assert body_b["large_blocked"] is False
    assert body_a["small_len"] < body_b["small_len"]
    assert (tmp_path / "a" / "storage" / body_a["stored"]).is_file()
    assert (tmp_path / "b" / "storage" / body_b["stored"]).is_file()


async def test_missing_pillow_raises_actionable_dependency_error(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    monkeypatch.setattr(pillow_driver_mod, "_PIL_AVAILABLE", False)
    img = Image.from_bytes(make_solid_png(10, 10))
    with pytest.raises(
        ImageDependencyError, match=r"swiftpy-framework>=0\.5\.2.*pillow>=11\.3\.0"
    ):
        await img.to_bytes()

    with pytest.raises(ImportError):
        await Image.from_bytes(make_solid_png(10, 10)).dominant_color()


async def test_application_loads_config_images_keys(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    cfg_dir = tmp_path / "config"
    cfg_dir.mkdir(parents=True, exist_ok=True)
    (cfg_dir / "images.py").write_text(
        "CONFIG = {'max_pixels': 12345, 'default_quality': 62, 'allow_private_urls': True}\n",
        encoding="utf-8",
    )
    app = Application(auto_discover_providers=False, project_root=tmp_path)
    mgr = app.container.resolve(ImageManager)
    assert mgr.max_pixels == 12345
    assert mgr.default_quality == 62
    assert mgr.allow_private_urls is True

    # Blank string env values fall back to defaults; malformed values raise ConfigurationError
    blank_app = Application(
        config={"images": {"max_pixels": "", "url_timeout": "", "max_url_redirects": ""}},
        auto_discover_providers=False,
        project_root=tmp_path / "blank",
    )
    blank_mgr = blank_app.container.resolve(ImageManager)
    assert blank_mgr.max_pixels == 25_000_000

    bad_app = Application(
        config={"images": {"max_pixels": "not-a-number"}},
        auto_discover_providers=False,
        project_root=tmp_path / "bad",
    )
    with pytest.raises(ConfigurationError, match="images.max_pixels"):
        bad_app.container.resolve(ImageManager)

    monkeypatch.setenv("IMAGE_MAX_PIXELS", "not-a-number")
    bad_env_dir = tmp_path / "bad_env"
    (bad_env_dir / "config").mkdir(parents=True, exist_ok=True)
    (bad_env_dir / "config" / "images.py").write_text(
        (Path("config/images.py")).read_text(encoding="utf-8"),
        encoding="utf-8",
    )
    env_app = Application(auto_discover_providers=False, project_root=bad_env_dir)
    with pytest.raises(ConfigurationError, match="images.max_pixels"):
        env_app.container.resolve(ImageManager)
