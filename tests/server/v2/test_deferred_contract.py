"""门后执行的契约跑在真闸门上：``GovernedGate(table="v2")`` + ``DocumentDeferredStore``。

同一套用例在内存存储与 Postgres 存储上各跑一遍（Postgres 没有时跳过，``XUANPU_TEST_REQUIRE=postgres``
时改成失败）。
"""

from __future__ import annotations

from datetime import timedelta
from typing import TYPE_CHECKING

import pytest

from server.contexts.governance import events as _events  # noqa: F401 —— 登记事件类型
from server.contexts.governance.adapters.documents import GovernanceDocuments
from server.contexts.governance.application.gate_service import GovernedGate
from server.kernel.commands import InMemoryCommandBus
from server.kernel.commands_deferred import DeferredRunner, DocumentDeferredStore
from server.kernel.gate.ports import SilencePlan
from server.kernel.gate.seal import SealKey
from server.kernel.storage.memory import MemoryStorage
from tests.contracts.deferred_suite import OWNER, DeferredContract, DeferredRig, T
from tests.fakes.gate import FakeSilence
from tests.fakes.models import FakeBudget
from tests.fakes.scheduler import FakeClock, FakeScheduler
from tests.fakes.scope import FakeScopeIssuer

if TYPE_CHECKING:
    from collections.abc import AsyncIterator
    from pathlib import Path

    from server.kernel.storage.ports import Storage

PLAN = SilencePlan(wait_until=T + timedelta(hours=24), remind_at=T + timedelta(hours=22))


class TestDeferredWithGovernedGate(DeferredContract):
    """真闸门、文档暂存、假定时器与假签发器上的门后执行。"""

    @pytest.fixture(autouse=True,
                    params=["memory", pytest.param("postgres", marks=pytest.mark.postgres)])
    async def _storage(self, request: pytest.FixtureRequest,
                       tmp_path: Path) -> AsyncIterator[None]:
        """内存存储或独占 schema 的 Postgres 存储；时钟从 ``T`` 起。"""
        self.clock = FakeClock(T)
        if request.param == "memory":
            self.storage: Storage = MemoryStorage(clock=lambda: self.clock.now)
            yield
            return
        from tests.contracts.test_storage_postgres import pg_storage

        dsn: str = request.getfixturevalue("postgres_dsn")
        async with pg_storage(dsn, tmp_path / "blobs") as (pg, _env):
            self.storage = pg
            yield

    def make_bus(self) -> DeferredRig:
        """第二版表的真闸门（久不回给 ``T+24h``）、同一把钥匙的总线、暂存与处理器。"""
        clock, storage = self.clock, self.storage
        now = lambda: clock.now  # noqa: E731
        key = SealKey()
        gate = GovernedGate(storage=lambda: storage, budget=FakeBudget, clock=now,
                            silence=lambda: FakeSilence(PLAN), table="v2", seal_key=key)
        store = DocumentDeferredStore(lambda: storage, clock=now)
        issuer = FakeScopeIssuer()
        scheduler = FakeScheduler(clock, storage, issuer=issuer)
        bus = InMemoryCommandBus(gate, deferred=store, clock=now, seal_key=key, v2=True,
                                 blobs=lambda: storage.blobs)
        runner = DeferredRunner(store=store, bus=lambda: bus, gate=lambda: gate,
                                storage=lambda: storage, issuer=lambda: issuer,
                                scheduler=lambda: scheduler, clock=now)
        return DeferredRig(bus=bus, gate=gate, store=store, runner=runner, clock=clock,
                           handler_calls=[], storage=storage, scheduler=scheduler)

    async def outcome(self, rig: DeferredRig, decision_id: str) -> str | None:
        """读判定文档上的结果。"""
        found = await GovernanceDocuments().decision(rig.storage.documents, OWNER, decision_id)
        assert found is not None
        return found[0].outcome
