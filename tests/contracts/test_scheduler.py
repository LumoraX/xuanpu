"""假定时器跑定时契约：内存、SQLite、Postgres 三种存储各一遍。"""

from __future__ import annotations

from typing import TYPE_CHECKING

import pytest

from server.kernel.storage.memory import MemoryStorage
from server.kernel.storage.sqlite import SqliteStorage
from tests.contracts.scheduler_suite import SchedulerContract
from tests.contracts.test_storage_postgres import PgEnv, close_env, open_env
from tests.fakes.scheduler import FakeClock, FakeScheduler

if TYPE_CHECKING:
    from server.kernel.scope import ScopeIssuer
    from server.kernel.storage.ports import Storage
    from server.kernel.workflow.ports import Scheduler


class _FakeSchedulerMixin:
    """假定时器的造法。"""

    def make_scheduler(self, clock: FakeClock, storage: Storage,
                       issuer: ScopeIssuer) -> Scheduler:
        """造 ``FakeScheduler``。"""
        return FakeScheduler(clock, storage, issuer=issuer)


class TestFakeSchedulerMemory(_FakeSchedulerMixin, SchedulerContract):
    """内存存储上的假定时器。"""

    async def make_storage(self) -> Storage:
        """新的内存存储。"""
        return MemoryStorage()


class TestFakeSchedulerSqlite(_FakeSchedulerMixin, SchedulerContract):
    """SQLite 存储上的假定时器。"""

    async def make_storage(self) -> Storage:
        """开一个新库。"""
        return await SqliteStorage.open(self.tmp / "x.db", blob_dir=self.tmp / "blobs")

    async def close_storage(self, storage: Storage) -> None:
        """关库。"""
        await storage.close()  # type: ignore[attr-defined]


@pytest.mark.postgres
class TestFakeSchedulerPostgres(_FakeSchedulerMixin, SchedulerContract):
    """Postgres 存储上的假定时器（没有数据库时跳过）。

    ``postgres_dsn`` 在 ``make_storage`` 里懒取，不在 ``fixturenames`` 里，根 conftest 认不出来，
    所以这里显式标 ``postgres``：没有数据库时按 ``[postgres]`` 跳过，CI 外部服务任务也能选中它。
    """

    env: PgEnv | None = None

    async def make_storage(self) -> Storage:
        """开一个新存储（独占 schema 与角色）。"""
        from server.kernel.storage.objectstore import LocalObjectStore
        from server.kernel.storage.postgres import PostgresStorage

        dsn: str = self.request.getfixturevalue("postgres_dsn")  # 没有数据库时跳过
        self.env = await open_env(dsn)
        return await PostgresStorage.open(
            self.env.app, self.env.namespace, blobs=LocalObjectStore(self.tmp / "blobs"))

    async def close_storage(self, storage: Storage) -> None:
        """删掉 schema 与角色。"""
        assert self.env is not None
        await close_env(self.env)


def test_fake_scheduler_exposes_its_clock() -> None:
    """``FakeScheduler.clock`` 是只读属性，交回构造时给的那个时钟。"""
    from datetime import UTC, datetime

    from server.kernel.storage.memory import MemoryStorage
    from tests.fakes.scheduler import FakeClock, FakeScheduler

    clock = FakeClock(datetime(2026, 12, 1, tzinfo=UTC))
    scheduler = FakeScheduler(clock, MemoryStorage())
    assert scheduler.clock is clock
    with pytest.raises(AttributeError):
        scheduler.clock = FakeClock(datetime(2026, 12, 2, tzinfo=UTC))  # type: ignore[misc]
