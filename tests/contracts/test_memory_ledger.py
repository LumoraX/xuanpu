"""记忆的真实现（``MemoryService``）过记忆契约：内存、SQLite、Postgres 三份存储各跑一遍。

第 3 波的 ``MemoryV2Contract`` 一并混进来：关系版图段关着（现算）跑一遍，段开着（投影）在内存与
Postgres 上再跑一遍（N5，开工前收口 C19）。
"""

from __future__ import annotations

from typing import TYPE_CHECKING, ClassVar

import pytest

from server.contexts.memory.application.service import MemoryService
from server.kernel.storage.memory import MemoryStorage
from server.kernel.storage.sqlite import SqliteStorage
from tests.contracts.memory_suite import T0, MemoryContract, MemoryV2Contract
from tests.contracts.test_storage_postgres import pg_storage

if TYPE_CHECKING:
    from collections.abc import AsyncIterator, Callable
    from datetime import datetime
    from pathlib import Path

    from server.contexts.memory.api import Entity, MemoryApi
    from server.contexts.memory.domain.model import EntityKind
    from server.kernel.scope import Scope
    from server.kernel.storage.ports import Storage


_KINDS: dict[str, EntityKind] = {"person": "person", "organization": "organization",
                                  "matter": "matter"}
"""契约里实体的种类（字符串）对到实体服务认的种类；主人自己不能另建。"""


class _Seeded(MemoryContract, MemoryV2Contract):
    """三份存储共用的钩子：实体经实体服务按给定 id 建；``relation_map`` 决定投影开不开。"""

    storage: Storage
    relation_map: ClassVar[bool] = False

    def make_memory(self, clock: Callable[[], datetime]) -> MemoryApi:
        """在 ``self.storage`` 上造记忆服务。"""
        storage = self.storage
        return MemoryService(storage=lambda: storage, clock=clock,
                             relation_map=self.relation_map)

    async def seed_entity(self, memory: MemoryApi, scope: Scope, entity: Entity) -> None:
        """按给定 id、种类、名字、别名、标签建实体。"""
        assert isinstance(memory, MemoryService)
        if await memory.entities_svc.get(scope, entity.id) is not None:
            return  # 同一主人另一个隔间里已建过（实体按主人存，断言与边按隔间分）
        kind = _KINDS[entity.kind]
        await memory.entities_svc.create(scope, kind=kind, name=entity.name,
                                         aliases=entity.aliases, label=entity.label,
                                         entity_id=entity.id)


class TestMemoryLedger(_Seeded):
    """内存存储。"""

    @pytest.fixture(autouse=True)
    def _env(self) -> None:
        """每条用例一份新的内存存储。"""
        self.storage = MemoryStorage(clock=lambda: T0)
        self.mem = self.make_memory(lambda: T0)


class TestMemoryLedgerSqlite(_Seeded):
    """SQLite 存储：每条用例在临时目录开一个新库。"""

    @pytest.fixture(autouse=True)
    async def _env(self, tmp_path: Path) -> AsyncIterator[None]:
        """开库、造服务；用例结束关库。"""
        storage = await SqliteStorage.open(tmp_path / "m.db", blob_dir=tmp_path / "blobs")
        self.storage = storage
        self.mem = self.make_memory(lambda: T0)
        try:
            yield
        finally:
            await storage.close()


class TestMemoryLedgerPostgres(_Seeded):
    """Postgres 存储（行级安全按主人隔离）；没有可用的库时跳过。"""

    @pytest.fixture(autouse=True)
    async def _env(self, postgres_dsn: str, tmp_path: Path) -> AsyncIterator[None]:
        """开一个用完即删的 schema 与运行时角色，造服务。"""
        async with pg_storage(postgres_dsn, tmp_path / "blobs") as (storage, _):
            self.storage = storage
            self.mem = self.make_memory(lambda: T0)
            yield


class TestMemoryLedgerProjected(TestMemoryLedger):
    """内存存储，关系版图投影开着。"""

    relation_map: ClassVar[bool] = True


class TestMemoryLedgerPostgresProjected(TestMemoryLedgerPostgres):
    """Postgres 存储，关系版图投影开着。"""

    relation_map: ClassVar[bool] = True
