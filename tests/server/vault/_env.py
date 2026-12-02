"""资料库命令测试共用的接线：内存存储、真服务、命令总线、撤回假实现与假定时器。"""

from __future__ import annotations

from datetime import UTC, datetime
from typing import TYPE_CHECKING

from server.contexts.vault import events as _events  # noqa: F401 —— 登记事件类型
from server.contexts.vault.application.export import VaultExportable
from server.contexts.vault.application.purge import PurgeHandler, PurgePlanner
from server.contexts.vault.application.service import VaultService
from server.contexts.vault.forms import command_specs, query_specs
from server.kernel.commands import InMemoryCommandBus
from server.kernel.events.memory import InMemoryEventBus
from server.kernel.scope import Label, Scope
from server.kernel.storage.memory import MemoryStorage
from tests.fakes.gate import FakeUndo, TableGate
from tests.fakes.models import FakeBudget
from tests.fakes.scheduler import FakeClock, FakeScheduler
from tests.fakes.scope import FakeScopeIssuer, scope_for

if TYPE_CHECKING:
    from server.kernel.commands import CommandResult

A = scope_for("own_a")
B = scope_for("own_b")
START = datetime(2026, 12, 1, 9, tzinfo=UTC)


class Env:
    """一套真资料库命令，接在同一份内存存储、假闸门与假撤回上。"""

    def __init__(self) -> None:
        """造齐服务、总线、定时与导出。"""
        self.clock = FakeClock(START)
        self.storage = MemoryStorage(clock=lambda: self.clock.now)
        self.issuer = FakeScopeIssuer()
        self.scheduler = FakeScheduler(self.clock, self.storage, issuer=self.issuer)
        self.vault = VaultService(self.storage, clock=lambda: self.clock.now)
        self.planner = PurgePlanner(self.scheduler, lambda: self.clock.now, 30)
        self.handler = PurgeHandler(self.vault, self.issuer, lambda: self.clock.now, 30)
        self.events = InMemoryEventBus(self.storage, issuer=self.issuer)
        self.events.on("workflow.TimerFired", self.handler.on_timer, name="vault.purge")
        self.bus = InMemoryCommandBus(TableGate(FakeBudget()))
        self.undo = FakeUndo(self.clock, self.bus)
        self.exportable = VaultExportable(self.storage, self.vault)
        specs = command_specs(vault=lambda: self.vault, undo=lambda: self.undo,
                              storage=lambda: self.storage, purge=lambda: self.planner)
        self.specs = specs
        for spec in specs:
            self.bus.register(spec)
        for query in query_specs(vault=lambda: self.vault):
            self.bus.register_query(query)

    async def upload(self, scope: Scope = A, data: bytes = b"hello", key: str = "uploads/upl_x",
                     content_type: str = "text/plain", **fields: object) -> CommandResult:
        """先把字节放进 uploads/ 再发 ``vault.upload_file``。"""
        ref = await self.storage.blobs.put(scope, key, data, content_type=content_type,
                                           label=Label(scope.compartment, "owner"))
        return await self.bus.dispatch(scope, "vault.upload_file", {"file": ref, **fields})
