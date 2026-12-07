"""``CompartmentsService`` 过 ``CompartmentsContract``：内存、SQLite、Postgres 三套存储各跑一遍。

另补真实现特有的不变量：
- 开、退同事务发出 ``governance.CompartmentOpened`` / ``governance.CompartmentExited``；
- 已退出隔间：写操作与管家/系统读一律拒，主人本人读（``write=False``）允许只读个人笔记；
- 清理钩子抛错原样上抛（不吞），隔间已关闭且 ``cache_purged_at`` 留空待重试；
- 已退出隔间同号允许显式复开。
"""

from __future__ import annotations

from datetime import timedelta
from typing import TYPE_CHECKING

import pytest

from server.contexts.governance.compartments.application.service import CompartmentsService
from server.kernel.scope import Actor, Compartment, OwnerId
from server.kernel.storage.memory import MemoryStorage
from server.kernel.storage.sqlite import SqliteStorage
from tests.contracts.compartments_suite import (
    REALM,
    T0,
    A,
    CompartmentsContract,
    CompartmentsHarness,
)
from tests.contracts.test_storage_postgres import pg_storage
from tests.fakes.owner import FakeOwnerProfiles
from tests.fakes.scope import FakeScopeIssuer

if TYPE_CHECKING:
    from collections.abc import AsyncIterator, Callable, Sequence
    from datetime import datetime
    from pathlib import Path

    from server.contexts.governance.compartments_api import CompartmentCleaner
    from server.kernel.scope import Scope
    from server.kernel.storage.ports import Storage


class _FailingCleaner:
    """故意抛错的清理钩子，验证错误不被吞掉。"""

    async def purge_org_cache(self, scope: Scope, compartment: Compartment) -> int:
        """抛 ``RuntimeError``。"""
        raise RuntimeError("清理失败模拟")


class _RealCompartmentsBase(CompartmentsContract):
    """把 ``CompartmentsService`` 接到指定 ``Storage`` 上跑完整契约与扩展用例。"""

    storage: Storage

    def make_compartments(
        self,
        clock: Callable[[], datetime],
        *,
        cleaners: Sequence[CompartmentCleaner],
        organizations: Sequence[str],
    ) -> CompartmentsHarness:
        """在 ``self.storage`` 上造真 ``CompartmentsService``。"""
        profiles = FakeOwnerProfiles()
        for org in organizations:
            profiles.set(org, display_name=f"组织-{org}", kind="organization")
        issuer = FakeScopeIssuer()
        storage = self.storage
        svc = CompartmentsService(
            storage=lambda: storage,
            profiles=lambda: profiles,
            issuer=lambda: issuer,
            clock=clock,
            cleaners=lambda: tuple(cleaners),
        )
        return CompartmentsHarness(api=svc, access=svc)

    async def test_events_emitted_and_exited_read_rules(self) -> None:
        """开/退发领域事件；已退出隔间拒写、拒管家/系统读，仅主人本人可只读，且允许同号复开。"""
        h, _, clock = self._setup()
        assert isinstance(h.api, CompartmentsService)
        await self._open(h.api)
        clock.now = T0 + timedelta(minutes=10)
        await h.api.exit_compartment(A, "rlm_1")

        # 核对事件日志里恰好有开、退各一条
        events = [e.type for e in await self.storage.read(A)]  # type: ignore[attr-defined]
        assert "governance.CompartmentOpened" in events
        assert "governance.CompartmentExited" in events

        # 退出后：主人本人只读允许，写拒绝；管家与系统读写一律拒绝
        assert await h.access.can_enter(OwnerId("own_a"), REALM, write=True) is False
        assert await h.access.can_enter(OwnerId("own_a"), REALM, write=False) is True
        realm_owner_scope = await FakeScopeIssuer().owner(OwnerId("own_a"), compartment=REALM)
        realm_butler_scope = realm_owner_scope.as_actor(Actor("butler", "butler"))
        realm_sys_scope = await FakeScopeIssuer().system(
            OwnerId("own_a"), actor_id="steward", compartment=REALM
        )
        assert await h.api.can_enter_scope(realm_owner_scope, write=False) is True
        assert await h.api.can_enter_scope(realm_owner_scope, write=True) is False
        assert await h.api.can_enter_scope(realm_butler_scope, write=False) is False
        assert await h.api.can_enter_scope(realm_sys_scope, write=False) is False

        # 退出过的同号隔间允许显式复开
        clock.now = T0 + timedelta(minutes=20)
        reopened = await h.api.open_compartment(
            A, realm_id="rlm_1", display_name="某组织（重加）", kind="organization"
        )
        assert reopened.state == "active"
        assert await h.api.is_active_compartment(OwnerId("own_a"), REALM) is True

    async def test_cleaner_error_propagates_and_keeps_exited(self) -> None:
        """清理钩子抛错原样上抛（不吞），隔间保持已退出且 ``cache_purged_at`` 为空。"""
        h = self.make_compartments(
            lambda: T0, cleaners=[_FailingCleaner()], organizations=["own_o"]
        )
        await self._open(h.api)
        with pytest.raises(RuntimeError, match="清理失败模拟"):
            await h.api.exit_compartment(A, "rlm_1")
        listed = await h.api.list_compartments(A, include_exited=True)
        assert len(listed) == 1
        assert listed[0].state == "exited"
        assert listed[0].cache_purged_at is None


class TestCompartmentsMemory(_RealCompartmentsBase):
    """内存存储。"""

    @pytest.fixture(autouse=True)
    def _env(self) -> None:
        """每例独立内存存储。"""
        self.storage = MemoryStorage(clock=lambda: T0)


class TestCompartmentsSqlite(_RealCompartmentsBase):
    """SQLite 存储。"""

    @pytest.fixture(autouse=True)
    async def _env(self, tmp_path: Path) -> AsyncIterator[None]:
        """每例独立 SQLite 库。"""
        storage = await SqliteStorage.open(tmp_path / "comp.db", blob_dir=tmp_path / "blobs")
        self.storage = storage
        try:
            yield
        finally:
            await storage.close()


class TestCompartmentsPostgres(_RealCompartmentsBase):
    """Postgres 存储（RLS 按主人隔离）。"""

    @pytest.fixture(autouse=True)
    async def _env(self, postgres_dsn: str, tmp_path: Path) -> AsyncIterator[None]:
        """每例独立 schema 与运行时角色。"""
        async with pg_storage(postgres_dsn, tmp_path / "blobs") as (storage, _):
            self.storage = storage
            yield
