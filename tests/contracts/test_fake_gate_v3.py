"""假闸门 ``TableGate(table="v3")`` 过 ``GateV3Contract``（W4-0 契约稿第 11 节）。"""

from __future__ import annotations

from typing import TYPE_CHECKING, Any, cast

from tests.contracts.gate_suite import DecisionView
from tests.contracts.gate_v3_suite import GateV3Contract
from tests.fakes.gate import TableGate

if TYPE_CHECKING:
    from server.kernel.gate.ports import Gate, GrantLookup, SilencePlanner
    from server.kernel.gate.seal import SealKey
    from server.kernel.models.ports import UsageBudget
    from server.kernel.owner.ports import OwnerProfiles
    from server.kernel.scope import Scope
    from tests.fakes.scheduler import FakeClock


class TestFakeGateV3(GateV3Contract):
    """假闸门开第三版表，过 ``GateV3Contract``。"""

    def make_gate_v3(
        self,
        budget: UsageBudget,
        *,
        grants: GrantLookup | None,
        silence: SilencePlanner | None,
        profiles: OwnerProfiles | None,
        clock: FakeClock,
        seal_key: SealKey,
    ) -> Gate:
        """开第三版表的假闸门。"""
        return TableGate(
            budget,
            grants=grants,
            silence=silence,
            table="v3",
            clock=lambda: clock.now,
            seal_key=seal_key,
            profiles=profiles,
        )

    def make_gate_v2(
        self,
        budget: UsageBudget,
        *,
        grants: GrantLookup | None,
        silence: SilencePlanner | None,
        clock: FakeClock,
        seal_key: SealKey,
    ) -> Gate:
        """开第二版表的假闸门。"""
        return TableGate(
            budget,
            grants=grants,
            silence=silence,
            table="v2",
            clock=lambda: clock.now,
            seal_key=seal_key,
        )

    async def view(self, gate: Gate, scope: Scope, decision_id: str) -> DecisionView:
        """从假闸门留痕取统一视图。"""
        record = cast("TableGate", gate).decisions[decision_id]
        assert record.owner_id == scope.owner_id
        return DecisionView(
            record.verdict,
            record.basis,
            record.grant_id,
            record.wait_until,
            record.waiting != "none" and record.resolution is None,
            record.resolution,
        )

    async def cross_compartment_events(self, gate: Gate, scope: Scope) -> list[dict[str, Any]]:
        """取假闸门记下的跨隔间请求载荷。"""
        return [
            payload
            for owner, payload in cast("TableGate", gate).cross_compartment_requested
            if owner == scope.owner_id
        ]
