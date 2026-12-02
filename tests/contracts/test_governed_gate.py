"""真闸门、真撤回登记处、真治理入口各自过契约。"""

from __future__ import annotations

from datetime import UTC, datetime
from typing import TYPE_CHECKING

from server.contexts.governance.adapters.documents import UNDOS, GovernanceDocuments
from server.contexts.governance.application.gate_service import GovernedGate
from server.contexts.governance.application.governance_service import GovernanceService
from server.contexts.governance.application.undo_service import UNDO_WINDOW, GovernedUndo
from server.contexts.governance.domain.models import Decision, RecordItem, UndoEntry
from server.kernel.gate.ports import Origin
from server.kernel.storage.memory import MemoryStorage
from tests.contracts.gate_suite import GateContract
from tests.contracts.governance_suite import T0, GovernanceContract
from tests.contracts.undo_suite import Notes, UndoContract, restore_bus

if TYPE_CHECKING:
    from server.contexts.governance.api import GovernanceApi, PendingDecision, Record
    from server.kernel.commands import CommandBus
    from server.kernel.gate.ports import Gate, UndoRegistry
    from server.kernel.models.ports import UsageBudget
    from server.kernel.scope import Scope
    from tests.fakes.scheduler import FakeClock

T = datetime(2026, 11, 30, 8, 0, tzinfo=UTC)


class TestGovernedGate(GateContract):
    """真闸门过判定表契约：每次新开一份内存存储。"""

    def make_gate(self, budget: UsageBudget) -> Gate:
        """按预算造真闸门。"""
        storage = MemoryStorage()
        return GovernedGate(storage=lambda: storage, budget=lambda: budget, clock=lambda: T)


class TestGovernedUndo(UndoContract):
    """真撤回登记处过撤回契约：存储与登记处共用同一个假时钟。"""

    def make_undo(self, clock: FakeClock, bus: CommandBus) -> UndoRegistry:
        """按假时钟与命令总线造真撤回登记处。"""
        storage = MemoryStorage(clock=lambda: clock.now)
        return GovernedUndo(storage=lambda: storage, bus=lambda: bus,
                            clock=lambda: clock.now)


class TestGovernanceService(GovernanceContract):
    """真治理入口过治理契约：入口与它转交的撤回登记处共用一份内存存储。"""

    def make_governance(self) -> GovernanceApi:
        """造空的治理入口；撤回走接了 ``notes.restore_title`` 的命令总线。"""
        self.storage = MemoryStorage()
        bus = restore_bus(Notes())
        undo = GovernedUndo(storage=lambda: self.storage, bus=lambda: bus,
                            clock=lambda: T0)
        return GovernanceService(storage=lambda: self.storage, undo=undo)

    async def seed_record(self, gov: GovernanceApi, scope: Scope, record: Record) -> None:
        """写一行留痕；带 ``undo_id`` 的再写一个同 id 的撤回句柄。"""
        docs = GovernanceDocuments()
        async with self.storage.unit_of_work(scope) as uow:
            await docs.append_record(uow, scope, RecordItem(
                id=record.id, at=record.at, actor=record.actor, kind="outcome",
                action=record.action, summary=record.summary, undo_id=record.undo_id,
                effect=record.effect, target=record.target, origin=record.origin,
                outcome=record.outcome, decision_id=record.decision_id))
            if record.undo_id is not None:
                await docs.put_undo(uow, scope, UndoEntry(
                    id=record.undo_id, command="notes.restore_title",
                    inverse={"title": "旧标题"}, summary=record.summary,
                    status="available", created_at=T0, expires_at=T0 + UNDO_WINDOW),
                    expected_version=None)

    async def seed_decision(self, gov: GovernanceApi, scope: Scope,
                            decision: PendingDecision) -> None:
        """写一件结果不明、等主人看的判定。"""
        async with self.storage.unit_of_work(scope) as uow:
            await GovernanceDocuments().put_decision(uow, scope, Decision(
                id=decision.decision_id, effect="owner_domain", action="mail.send",
                target=None, origin=Origin.OWNER_SAID, tainted=False,
                summary=decision.summary, verdict="allow", rule="R3", reason="测试",
                waiting="unknown_outcome", created_at=decision.created_at,
                commission_id=decision.commission_id), expected_version=None)

    async def undone(self, gov: GovernanceApi, scope: Scope) -> set[str]:
        """读回状态为 ``done`` 的撤回句柄 id。"""
        page = await self.storage.documents.query(scope, UNDOS, where={"status": "done"})
        return {d.id for d in page.items}
