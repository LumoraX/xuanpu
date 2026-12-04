"""组合根的生产接线：平台端口、核心存储、多端口资源、迁移集合登记、事件模块发现，与各线命令的
CI 检查（组合全部真组合模块、缺的端口补假实现，收尾必须成功）。
"""

from __future__ import annotations

import base64
import sys
from contextlib import asynccontextmanager
from pathlib import Path
from typing import TYPE_CHECKING, Any, cast

import pytest

import server.composition as composition
from server.api import create_app
from server.composition import (
    PLATFORM_PORTS,
    Composer,
    MissingPort,
    compose_all,
    declared_migration_sets,
    import_event_modules,
    lane_modules,
)
from server.kernel.commands import CommandBus
from server.kernel.config import ServerConfig
from server.kernel.config_sections import V1Config
from server.kernel.events.ports import EventReader
from server.kernel.gate.ports import Gate
from server.kernel.owner.identity.credential_store import CredentialStore
from server.kernel.owner.identity.store import IdentityStore
from server.kernel.scope import ScopeIssuer
from server.kernel.secrets import SecretVault
from server.kernel.storage.controlplane.store import ControlPlaneStore
from server.kernel.storage.memory import MemoryStorage
from server.kernel.storage.objectstore import ObjectStore
from server.kernel.storage.ports import OwnerInventory, Storage
from server.kernel.storage.sqlite import SqliteStorage
from tests.fakes.composition_platform import RESOLVED
from tests.fakes.gate import TableGate
from tests.fakes.models import FakeBudget
from tests.fakes.scope import FakeScopeIssuer, scope_for
from tests.fakes.secrets import MemorySecretVault

if TYPE_CHECKING:
    from collections.abc import AsyncIterator

KEY = base64.b64encode(b"k" * 32).decode()
FILLER = "tests.fakes.composition_filler"


def config(tmp: Path | None = None, **core: Any) -> ServerConfig:
    """第一版开着、测试认证开着的配置；``core`` 是 ``v1.core`` 段。"""
    return ServerConfig.model_validate({
        "data_dir": str(tmp or "/var/lib/xuanpu"), "root_key_hash": "a" * 64,
        "master_keys": {"k1": KEY}, "primary_master_key": "k1",
        "v1": {"enabled": True, "test_auth": True, "core": core}})


@asynccontextmanager
async def _thing(_: ServerConfig) -> AsyncIterator[object]:
    """一项交出 MemoryStorage 的资源。"""
    yield MemoryStorage()


# ---- I7：各线的真组合模块 + 补齐的假实现，收尾必须成功 ----


def test_all_lane_modules_compose_with_filler() -> None:
    """全部真组合模块加补齐模块：收尾成功，命令都登记进了总线（没表单、没效应的会在这里失败）。"""
    composer = compose_all(config(), modules=[*lane_modules(), FILLER])
    assert "server.composition.core" in lane_modules()
    bus = cast("CommandBus", composer.port(CommandBus))
    assert {f.command for f in bus.forms("zh")} == set(composer.commands())
    assert Storage in composer.promised_ports()  # 核心存储由资源交出，补齐模块没有盖掉它


def test_filler_skips_provided_and_promised_ports() -> None:
    """补齐模块只补没交出、也不会有的端口：资源会交出的与平台端口都不补。"""
    composer = compose_all(config(), modules=["server.composition.core", FILLER])
    ports = composer.ports()
    assert Storage not in ports and EventReader not in ports and OwnerInventory not in ports
    assert not set(PLATFORM_PORTS) & set(ports)
    assert set(PLATFORM_PORTS) <= composer.promised_ports()


# ---- I3：add_resource 交出多个端口 ----


@pytest.mark.v2_off
async def test_resource_provides_several_ports() -> None:
    """一项资源交出一组端口：每个端口拿到的都是同一个值；关掉后都收回。"""
    full = config()
    composer = Composer(full.v1, server=full)
    composer.provide(Gate, TableGate(FakeBudget()))
    composer.provide(ScopeIssuer, FakeScopeIssuer())
    composer.add_resource("db", _thing, provides=(Storage, EventReader))
    assert {Storage, EventReader} <= composer.promised_ports()
    composer.finish()
    async with composer.run():
        assert composer.port(Storage) is composer.port(EventReader)
    assert Storage not in composer.ports() and EventReader not in composer.ports()


def test_resource_tuple_conflicts() -> None:
    """一组端口里有重复的、或有已被交出的，都报错。"""
    composer = Composer(V1Config(enabled=True))
    with pytest.raises(ValueError, match="重复"):
        composer.add_resource("a", _thing, provides=(Storage, Storage))
    composer.provide(EventReader, object())
    with pytest.raises(ValueError, match="EventReader"):
        composer.add_resource("b", _thing, provides=(Storage, EventReader))


# ---- I2：平台端口 ----


def test_platform_ports_count_as_promised() -> None:
    """要平台端口的线：收尾时不报缺；它们在 promised_ports 里，直到交出。"""
    composer = Composer(V1Config(enabled=False))
    composer.require(SecretVault)
    composer.finish()
    assert SecretVault in composer.promised_ports()
    composer.provide_platform(SecretVault, MemorySecretVault())
    assert SecretVault not in composer.promised_ports()


def test_provide_platform_rejects_other_ports_and_overrides() -> None:
    """只收平台端口；已有实现时不悄悄盖掉。"""
    composer = Composer(V1Config())
    with pytest.raises(ValueError, match="不是平台端口"):
        composer.provide_platform(Storage, MemoryStorage())
    composer.provide(SecretVault, MemorySecretVault())
    with pytest.raises(ValueError, match="SecretVault"):
        composer.provide_platform(SecretVault, MemorySecretVault())


async def test_run_without_platform_ports_names_them() -> None:
    """要了平台端口却没人交出就开跑：MissingPort 说出缺的。"""
    composer = compose_all(config(), modules=["tests.fakes.composition_platform"])
    with pytest.raises(MissingPort, match="SecretVault"):
        async with composer.run():
            pass


async def test_app_lifespan_provides_platform_ports(world: Any) -> None:
    """应用生命周期把平台的五样交给组合根：要它们的线在就绪回调里取到的正是平台的实现。"""
    composer = compose_all(config(), modules=["tests.fakes.composition_platform"])
    app = create_app(world.platform, composer=composer)
    RESOLVED.clear()
    async with app.router.lifespan_context(app):
        platform = world.platform
        assert RESOLVED == {
            SecretVault: platform.vault, ControlPlaneStore: platform.store,
            IdentityStore: platform.identity.store,
            CredentialStore: platform.identity.store.credentials,
            ObjectStore: platform.objects}


async def test_app_lifespan_keeps_composed_platform_fakes(world: Any) -> None:
    """组合模块已接上的平台端口（测试的假密钥库）不被平台盖掉。"""
    composer = compose_all(config(), modules=["tests.fakes.composition"])
    app = create_app(world.platform, composer=composer)
    async with app.router.lifespan_context(app):
        assert isinstance(composer.port(SecretVault), MemorySecretVault)
        assert composer.port(ControlPlaneStore) is world.platform.store


# ---- I3：核心存储 ----


async def test_core_memory_backend_provides_storage_ports() -> None:
    """缺省的内存后端：资源打开后 Storage、EventReader、OwnerInventory 是同一个 MemoryStorage。"""
    composer = compose_all(config(), modules=["server.composition.core", FILLER])
    async with composer.run():
        storage = composer.port(Storage)
        assert isinstance(storage, MemoryStorage)
        assert composer.port(EventReader) is storage is composer.port(OwnerInventory)
        assert [e.name for e in composer.exportables()] == ["documents"]


async def test_core_sqlite_backend_and_export(tmp_path: Path) -> None:
    """SQLite 后端：缺省库文件在数据目录，打开时迁好 core；登记的导出能删掉主人的文档。"""
    composer = compose_all(config(tmp_path, backend="sqlite"),
                           modules=["server.composition.core", FILLER])
    owner = scope_for("own_a")
    async with composer.run():
        storage = composer.port(Storage)
        assert isinstance(storage, SqliteStorage)
        async with storage.unit_of_work(owner) as uow:
            await uow.documents.put(owner, "t.x", "1", {"a": 1}, label=_label(),
                                    expected_version=None)
        (exportable,) = composer.exportables()
        await exportable.erase(owner)
        assert await storage.documents.get(owner, "t.x", "1") is None
    assert (tmp_path / "core.db").exists() and (tmp_path / "core-blobs").is_dir()


def _label() -> Any:
    """主人标签。"""
    from server.kernel.scope import OWNER_LABEL

    return OWNER_LABEL


def test_core_section_validates() -> None:
    """Postgres 后端要运行时连接串；SQLite 路径要绝对；迁移角色缺省同运行时。"""
    with pytest.raises(ValueError, match="postgres_dsn"):
        config(backend="postgres")
    with pytest.raises(ValueError, match="绝对路径"):
        config(backend="sqlite", sqlite_path="core.db")
    section = config(backend="postgres", postgres_dsn="postgresql://app@db/x").v1.core
    assert section.migrate_dsn() == "postgresql://app@db/x"
    with pytest.raises(ValueError):
        config(pool_acquire_timeout_seconds=0)


# ---- 迁移集合登记 ----


def test_migration_set_registry() -> None:
    """core 总在最前；声明两次只算一次；没有的集合报错。"""
    composer = Composer(V1Config())
    composer.migration_set("agenda")
    composer.migration_set("memory")
    composer.migration_set("agenda")
    composer.migration_set("core")
    assert composer.migration_sets() == ("core", "agenda", "memory")
    with pytest.raises(ValueError, match="nope"):
        composer.migration_set("nope")


def test_declared_migration_sets_without_finishing() -> None:
    """migrate 用的集合清单：调一遍组合模块，不收尾——端口不齐也拿得到。"""
    assert declared_migration_sets(config())[0] == "core"


async def test_sqlite_open_requires_core(tmp_path: Path) -> None:
    """SQLite 核心存储的迁移集合里必须有 core。"""
    with pytest.raises(ValueError, match="core"):
        await SqliteStorage.open(tmp_path / "x.db", blob_dir=tmp_path / "b",
                                 migration_sets=("agenda",))


async def test_migrate_core_sqlite_records_ledger(tmp_path: Path) -> None:
    """migrate_core 在 SQLite 上迁 core，再迁一次什么都不执行。"""
    from server.kernel.storage.opening import migrate_core

    section = config(tmp_path, backend="sqlite").v1.core
    first = await migrate_core(section, data_dir=tmp_path, migration_sets=("core",))
    assert [(m.migration_set, m.version) for m in first] == [("core", 1)]
    assert await migrate_core(section, data_dir=tmp_path, migration_sets=("core",)) == []


# ---- M10：事件模块发现 ----


def test_import_event_modules_finds_every_events_file() -> None:
    """contexts 与 kernel 下每个 events.py 都被导入。"""
    names = import_event_modules()
    root = Path(composition.__file__).resolve().parents[1]
    expected = {".".join(p.relative_to(root.parent).with_suffix("").parts)
                for base in ("contexts", "kernel") for p in (root / base).rglob("events.py")
                if "__pycache__" not in p.parts}
    assert set(names) == expected
    assert "server.kernel.workflow.events" in names
    assert all(name in sys.modules for name in names)


def test_compose_all_imports_event_modules(monkeypatch: pytest.MonkeyPatch) -> None:
    """compose_all 有模块要调时先导入事件模块；什么都不调时不导入。"""
    calls: list[int] = []
    monkeypatch.setattr(composition, "import_event_modules", lambda: calls.append(1) or [])
    compose_all(config(), modules=["tests.fakes.composition"])
    assert calls == [1]
    compose_all(ServerConfig.model_validate({
        "data_dir": "/x", "root_key_hash": "a" * 64, "master_keys": {"k1": KEY},
        "primary_master_key": "k1", "v1": {"enabled": False}, "models": {
            "base_url": "http://gw/v1", "api_key": "k",
            "tiers": {t: {"model": t} for t in ("fast", "balanced", "deep")}}}))
    assert calls == [1]
