"""事务测试共用的夹具：一套互相接好的假端口，交出 ``AgendaPorts``。

时钟从 ``START``（UTC 2026-12-01 00:00，上海 08:00）起；主人时区默认上海。后面的任务在这里补
``install()``（登记命令、查询、到点处理器，并交回 ``AgendaService``）。
"""

from __future__ import annotations

from datetime import UTC, datetime
from typing import TYPE_CHECKING

from server.contexts.agenda.application.ports import AgendaPorts
from server.contexts.agenda.application.wiring import install
from server.kernel.commands import InMemoryCommandBus
from server.kernel.config_sections.agenda import AgendaSection
from server.kernel.events.memory import InMemoryEventBus
from server.kernel.storage.memory import MemoryStorage
from tests.fakes.gate import FakeUndo, TableGate
from tests.fakes.models import FakeBudget
from tests.fakes.notify import RecordingNotifier
from tests.fakes.owner import FakeOwnerProfiles
from tests.fakes.scheduler import FakeClock, FakeScheduler
from tests.fakes.scope import FakeScopeIssuer
from tests.fakes.sources import FakeSourceDirectory

if TYPE_CHECKING:
    from server.contexts.agenda.application.service import AgendaService

START = datetime(2026, 12, 1, 0, 0, tzinfo=UTC)
"""假时钟的起点：上海 2026-12-01 08:00。"""


class Harness:
    """事务测试的一整套假端口；每条用例一个新的。"""

    def __init__(self) -> None:
        """按依赖顺序造好各个假实现。"""
        self.clock = FakeClock(START)
        self.storage = MemoryStorage(clock=self.now)
        self.issuer = FakeScopeIssuer()
        self.gate = TableGate(FakeBudget())
        self.bus = InMemoryCommandBus(self.gate)
        self.undo = FakeUndo(self.clock, self.bus)
        self.scheduler = FakeScheduler(self.clock, self.storage, issuer=self.issuer)
        self.profiles = FakeOwnerProfiles(timezone="Asia/Shanghai")
        self.notifier = RecordingNotifier(clock=self.clock, profiles=self.profiles)
        self.sources = FakeSourceDirectory()
        self.events = InMemoryEventBus(self.storage, issuer=self.issuer)

    def now(self) -> datetime:
        """假时钟的当前时间。"""
        return self.clock.now

    def ports(self) -> AgendaPorts:
        """把假实现装成事务的端口包；配置段用默认值。"""
        return AgendaPorts(
            storage=self.storage, bus=self.bus, undo=self.undo, scheduler=self.scheduler,
            notifier=self.notifier, sources=self.sources, profiles=self.profiles,
            issuer=self.issuer, clock=lambda: self.clock.now, settings=AgendaSection(),
        )

    async def settle(self) -> None:
        """等事件总线把已提交的事件都分发完。"""
        await self.events.idle()

    def install(self, *, timers: bool = True) -> AgendaService:
        """把事务的命令、查询登记到命令总线上，到点处理器登记到事件总线上；交回 ``AgendaApi``。"""
        return install(self.bus, self.events if timers else None, self.ports)

    async def tick(self, seconds: float) -> None:
        """时钟往前走 ``seconds`` 秒，并等到点的处理都做完（含处理里又排出的事件）。"""
        await self.clock.advance(seconds)
        await self.settle()
