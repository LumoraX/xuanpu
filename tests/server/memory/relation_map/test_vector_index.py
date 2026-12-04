"""向量索引的 SQLite、Postgres 实现过 ``VectorIndexContract``（契约稿第 8.3 节），另验行级安全与同事务回滚。"""

from __future__ import annotations

from typing import TYPE_CHECKING, Any

import pytest

from server.kernel.scope import OWNER_LABEL
from server.kernel.storage.sqlite import SqliteStorage
from server.kernel.storage.vector_postgres import PostgresVectorIndex
from server.kernel.storage.vector_sqlite import SqliteVectorIndex
from tests.contracts.vector_suite import M1, NS, VectorIndexContract
from tests.fakes.scope import scope_for
from tests.server.memory.relation_map._pg import pg_vector_storage

if TYPE_CHECKING:
    from collections.abc import AsyncIterator
    from pathlib import Path

A = scope_for("own_a")


class TestSqliteVectorIndex(VectorIndexContract):
    """SQLite 实现。"""

    @pytest.fixture(autouse=True)
    async def _env(self, tmp_path: Path) -> AsyncIterator[None]:
        """开一个迁过 ``memory_vector`` 的库。"""
        self.storage = await SqliteStorage.open(tmp_path / "v.db", blob_dir=tmp_path / "b",
                                                migration_sets=("core", "memory_vector"))
        try:
            yield
        finally:
            await self.storage.close()

    def make_index(self, max_rows: int) -> Any:
        """每次造新的（库是同一个，用例之间库不同）。"""
        return SqliteVectorIndex.of(self.storage, max_rows=max_rows)

    async def test_rolls_back_with_unit_of_work(self) -> None:
        """事务里存的向量随事务回滚。"""
        index = self.make_index(10)
        with pytest.raises(RuntimeError):
            async with self.storage.unit_of_work(A):
                await index.upsert(A, NS, "a1", (1.0, 0.0), model=M1, label=OWNER_LABEL)
                raise RuntimeError("注入的错")
        assert await index.count(A, NS) == 0

    async def test_cache_sees_writes(self) -> None:
        """缓存热了以后再写，检索看得到新的。"""
        index = self.make_index(10)
        await index.upsert(A, NS, "a1", (1.0, 0.0), model=M1, label=OWNER_LABEL)
        assert [h.id for h in await index.search(A, NS, (0.0, 1.0), model=M1)] == ["a1"]
        await index.upsert(A, NS, "a2", (0.0, 1.0), model=M1, label=OWNER_LABEL)
        assert [h.id for h in await index.search(A, NS, (0.0, 1.0), model=M1)] == ["a2", "a1"]


class TestPostgresVectorIndex(VectorIndexContract):
    """Postgres 实现（行级安全按主人）。"""

    @pytest.fixture(autouse=True)
    async def _env(self, postgres_dsn: str, tmp_path: Path) -> AsyncIterator[None]:
        """一次性 schema。"""
        async with pg_vector_storage(postgres_dsn, tmp_path / "b") as (storage, namespace):
            self.storage, self.namespace = storage, namespace
            yield

    def make_index(self, max_rows: int) -> Any:
        """在这份存储上造。"""
        return PostgresVectorIndex.of(self.storage, self.namespace, max_rows=max_rows)

    async def test_rolls_back_with_unit_of_work(self) -> None:
        """事务里存的向量随事务回滚。"""
        index = self.make_index(10)
        with pytest.raises(RuntimeError):
            async with self.storage.unit_of_work(A):
                await index.upsert(A, NS, "a1", (1.0, 0.0), model=M1, label=OWNER_LABEL)
                raise RuntimeError("注入的错")
        assert await index.count(A, NS) == 0
