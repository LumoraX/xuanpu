"""``GrantsService`` 过长期授权契约（契约稿第 5、11.1 节），内存与 Postgres 两种存储各一遍。

``GrantsContract`` 的夹具自建 ``MemoryStorage``；这里覆盖 ``_env``，Postgres 时换成独占 schema 的
``PostgresStorage``（没有 Postgres 时跳过，``XUANPU_TEST_REQUIRE=postgres`` 时改成失败）。
"""

from __future__ import annotations

from datetime import timedelta
from typing import TYPE_CHECKING, Any

import pytest

from server.contexts.governance import events as _events  # noqa: F401 —— 登记事件类型
from server.contexts.governance.grants.application.factory import build_service, oc_catalog
from server.contexts.governance.grants.domain.model import GrantLimits
from server.kernel.storage.memory import MemoryStorage
from tests.contracts.grants_suite import T0, GrantsContract
from tests.fakes.agenda import FakeAgenda
from tests.fakes.memory import FakeMemory
from tests.fakes.owner import FakeOwnerProfiles
from tests.fakes.scheduler import FakeClock, FakeScheduler
from tests.fakes.scope import FakeScopeIssuer

if TYPE_CHECKING:
    from collections.abc import AsyncIterator, Callable
    from datetime import datetime
    from pathlib import Path

    from server.contexts.agenda.api import AgendaApi
    from server.contexts.governance.api import GrantsApi
    from server.contexts.memory.api import MemoryApi
    from server.kernel.gate.ports import GrantLookup
    from server.kernel.owner.ports import OwnerProfiles
    from server.kernel.storage.ports import Storage


def real_grants(storage: Storage, agenda: AgendaApi, memory: MemoryApi,
                clock: Callable[[], datetime], profiles: OwnerProfiles,
                oc_actions: frozenset[str]) -> Any:
    """真实现：定时排在同一份存储上的假定时器里。"""
    scheduler = FakeScheduler(FakeClock(T0), storage, issuer=FakeScopeIssuer())
    catalog = oc_catalog(oc_actions)
    return build_service(storage=lambda: storage, agenda=lambda: agenda, memory=lambda: memory,
                         profiles=lambda: profiles, scheduler=lambda: scheduler,
                         catalog=lambda: catalog, clock=clock, limits=GrantLimits())


class TestGrantsService(GrantsContract):
    """真实现过契约；存储参数化。"""

    def make_grants(self, storage: Storage, agenda: AgendaApi, memory: MemoryApi,
                    clock: Callable[[], datetime], profiles: OwnerProfiles,
                    oc_actions: frozenset[str]) -> Any:
        """接上真实现。"""
        return real_grants(storage, agenda, memory, clock, profiles, oc_actions)

    @pytest.fixture(autouse=True,
                    params=["memory", pytest.param("postgres", marks=pytest.mark.postgres)])
    async def _env(self, request: pytest.FixtureRequest,  # type: ignore[override]
                   tmp_path: Path) -> AsyncIterator[None]:
        """同基类，只是存储按参数选内存或 Postgres。"""
        self.now = T0
        if request.param == "memory":
            self._wire(MemoryStorage(clock=lambda: self.now))
            yield
            return
        from tests.contracts.test_storage_postgres import pg_storage

        dsn: str = request.getfixturevalue("postgres_dsn")
        async with pg_storage(dsn, tmp_path / "blobs") as (pg, _env):
            self._wire(pg)
            yield

    def _wire(self, storage: Storage) -> None:
        """在给的存储上造日程、记忆与待测实现。"""
        self.storage = storage  # type: ignore[assignment]
        self.profiles = FakeOwnerProfiles(timezone="Asia/Shanghai")
        self.agenda = FakeAgenda(storage, profiles=self.profiles,  # type: ignore[arg-type]
                                 clock=lambda: self.now)
        self.memory = FakeMemory(storage, clock=lambda: self.now)  # type: ignore[arg-type]
        made = self.make_grants(storage, self.agenda, self.memory, lambda: self.now,
                                self.profiles, frozenset({
                                    "outbound.send_mail", "outbound.send_message",
                                    "outbound.send_invite", "outbound.respond_invite"}))
        self.api: GrantsApi = made
        self.lookup: GrantLookup = made


def test_limits_defaults_match_config() -> None:
    """领域上限的默认值与配置段 ``v2.grants`` 一致。"""
    from server.kernel.config_sections.v2_grants import GrantsSection

    section, limits = GrantsSection(), GrantLimits()
    assert (section.default_days, section.max_days, section.expiry_notice_days) == (
        limits.default_days, limits.max_days, limits.expiry_notice_days)
    assert timedelta(days=limits.proposal_days) == timedelta(days=7)
