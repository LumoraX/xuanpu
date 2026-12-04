"""真闸门 ``GovernedGate(table="v2")`` 过第二版闸门契约（W3-0 契约稿第 11.1 节，开工前收口 C17、C20）。"""

from __future__ import annotations

from typing import TYPE_CHECKING

from server.contexts.governance import events as _events  # noqa: F401 —— 登记事件类型
from server.contexts.governance.adapters.documents import GovernanceDocuments
from server.contexts.governance.application.gate_service import GovernedGate
from server.kernel.storage.memory import MemoryStorage
from tests.contracts.gate_suite import BUTLER_A, A, DecisionView, oc
from tests.contracts.gate_suite_v2_extra import GateV2ExtraContract

if TYPE_CHECKING:
    from server.kernel.gate.ports import Gate, GrantLookup, SilencePlanner
    from server.kernel.gate.seal import SealKey
    from server.kernel.models.ports import UsageBudget
    from server.kernel.scope import Scope
    from tests.fakes.scheduler import FakeClock


class TestGovernedGateV2(GateV2ExtraContract):
    """真闸门开第二版表：每个闸门一份内存存储，``view``、``grant_used`` 从存储里读。"""

    def _storage_of(self, gate: Gate) -> MemoryStorage:
        """取这个闸门的存储。"""
        return self._storages[id(gate)]

    def make_gate(self, budget: UsageBudget, *, grants: GrantLookup | None,
                  silence: SilencePlanner | None, clock: FakeClock, seal_key: SealKey) -> Gate:
        """开第二版表的真闸门，存储与闸门共用假时钟。"""
        storage = MemoryStorage(clock=lambda: clock.now)
        gate = GovernedGate(storage=lambda: storage, budget=lambda: budget,
                            clock=lambda: clock.now,
                            grants=(lambda: grants) if grants else None,
                            silence=(lambda: silence) if silence else None,
                            table="v2", seal_key=seal_key)
        if not hasattr(self, "_storages"):
            self._storages: dict[int, MemoryStorage] = {}
        self._storages[id(gate)] = storage
        return gate

    async def view(self, gate: Gate, scope: Scope, decision_id: str) -> DecisionView:
        """读判定文档拼统一视图。"""
        found = await GovernanceDocuments().decision(
            self._storage_of(gate).documents, scope, decision_id)
        assert found is not None
        d, _ = found
        return DecisionView(d.verdict, d.basis, d.grant_id, d.wait_until, d.is_waiting,
                            d.resolution)

    async def grant_used(self, gate: Gate, scope: Scope) -> list[str]:
        """读这位主人的 ``governance.GrantUsed`` 事件里的判定号。"""
        events = await self._storage_of(gate).read(scope, types={"governance.GrantUsed"})
        return [e.payload["decision_id"] for e in events]

    async def test_confirm_sets_waiting_and_requests_decision(self, seal_key: SealKey) -> None:
        """confirm 的判定在等主人定，并在同一事务里追加一条 DecisionRequested。"""
        gate = self.gate_with(seal_key)
        decision = await gate.decide(oc())
        assert decision.verdict == "confirm"
        view = await self.view(gate, A, decision.decision_id)
        assert (view.waiting, view.resolution) == (True, None)
        events = await self._storage_of(gate).read(A)
        assert [e.type for e in events] == ["governance.GateDecided",
                                            "governance.DecisionRequested"]
        requested = events[1].payload
        assert (requested["decision_id"], requested["kind"], requested["action"]) == (
            decision.decision_id, "confirm", "outbound.send")

    async def test_repeat_unknown_appends_nothing(self, seal_key: SealKey) -> None:
        """重复记 ``unknown`` 是真的空操作：不再追加 ``EffectRecorded``、``DecisionRequested``。"""
        gate = self.gate_with(seal_key)
        decision = await gate.decide(oc())
        await gate.resolve(A, decision.decision_id, approved=True)
        await gate.record(BUTLER_A, decision.decision_id, outcome="unknown", receipt_ref=None)
        before = len(await self._storage_of(gate).read(A))
        await gate.record(BUTLER_A, decision.decision_id, outcome="unknown", receipt_ref=None)
        assert len(await self._storage_of(gate).read(A)) == before
