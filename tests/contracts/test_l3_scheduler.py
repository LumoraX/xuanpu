"""L3 真实现 ``DurableScheduler`` 跑定时契约：内存、SQLite、Postgres 三种存储各一遍。"""

from __future__ import annotations

from typing import TYPE_CHECKING

import pytest

from server.kernel.storage.memory import MemoryStorage
from server.kernel.storage.sqlite import SqliteStorage
from server.kernel.workflow.scheduler import DurableScheduler
from tests.contracts.scheduler_suite import SchedulerContract
from tests.contracts.test_storage_postgres import PgEnv, close_env, open_env

if TYPE_CHECKING:
    from server.kernel.scope import ScopeIssuer
    from server.kernel.storage.ports import Storage
    from server.kernel.workflow.ports import Scheduler
    from tests.fakes.scheduler import FakeClock


class _DurableMixin:
    """真定时器的造法：不挂在假时钟上，推进后自己触发。"""

    sched: DurableScheduler

    def make_scheduler(self, clock: FakeClock, storage: Storage,
                       issuer: ScopeIssuer) -> Scheduler:
        """造 ``DurableScheduler``，时钟取假时钟的 ``now``。"""
        return DurableScheduler(storage, issuer=issuer, now=lambda: clock.now)

    async def advance(self, clock: FakeClock, seconds: float) -> None:
        """推进假时钟后，由定时器自己触发到点的定时。"""
        await clock.advance(seconds)
        await self.sched.fire_due()

    async def close_scheduler(self, scheduler: Scheduler) -> None:
        """停机。"""
        assert isinstance(scheduler, DurableScheduler)
        scheduler.close()


class TestDurableSchedulerMemory(_DurableMixin, SchedulerContract):
    """内存存储上的真定时器。"""

    async def make_storage(self) -> Storage:
        """新的内存存储。"""
        return MemoryStorage()


class TestDurableSchedulerSqlite(_DurableMixin, SchedulerContract):
    """SQLite 存储上的真定时器。"""

    async def make_storage(self) -> Storage:
        """开一个新库。"""
        return await SqliteStorage.open(self.tmp / "x.db", blob_dir=self.tmp / "blobs")

    async def close_storage(self, storage: Storage) -> None:
        """关库。"""
        await storage.close()  # type: ignore[attr-defined]


@pytest.mark.postgres
class TestDurableSchedulerPostgres(_DurableMixin, SchedulerContract):
    """Postgres 存储上的真定时器（没有数据库时跳过）。"""

    env: PgEnv | None = None

    async def make_storage(self) -> Storage:
        """开一个新存储（独占 schema 与角色）。"""
        from server.kernel.storage.objectstore import LocalObjectStore
        from server.kernel.storage.postgres import PostgresStorage

        dsn: str = self.request.getfixturevalue("postgres_dsn")
        self.env = await open_env(dsn)
        return await PostgresStorage.open(
            self.env.app, self.env.namespace, blobs=LocalObjectStore(self.tmp / "blobs"))

    async def close_storage(self, storage: Storage) -> None:
        """删掉 schema 与角色。"""
        assert self.env is not None
        await close_env(self.env)
