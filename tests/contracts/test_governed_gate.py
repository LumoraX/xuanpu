"""真闸门 ``GovernedGate`` 过判定表契约（Task 4、5 往本文件追加撤回的契约）。"""

from __future__ import annotations

from datetime import UTC, datetime
from typing import TYPE_CHECKING

from server.contexts.governance.application.gate_service import GovernedGate
from server.kernel.storage.memory import MemoryStorage
from tests.contracts.gate_suite import GateContract

if TYPE_CHECKING:
    from server.kernel.gate.ports import Gate
    from server.kernel.models.ports import UsageBudget

T = datetime(2026, 11, 30, 8, 0, tzinfo=UTC)


class TestGovernedGate(GateContract):
    """真闸门过判定表契约：每次新开一份内存存储。"""

    def make_gate(self, budget: UsageBudget) -> Gate:
        """按预算造真闸门。"""
        storage = MemoryStorage()
        return GovernedGate(storage=lambda: storage, budget=lambda: budget, clock=lambda: T)
