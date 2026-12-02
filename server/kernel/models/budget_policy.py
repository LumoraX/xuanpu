"""月度预算：用量状态的判定，与按用途放行的 ``MonthlyBudget``（规范第 5.4 节）。"""

from __future__ import annotations

from typing import TYPE_CHECKING

from server.kernel.models.ports import STOPPED_NEAR_CAP, BudgetVerdict

if TYPE_CHECKING:
    from decimal import Decimal

    from server.kernel.models.ports import BudgetState, UsagePurpose
    from server.kernel.models.usage import Cap, UsageLedger
    from server.kernel.scope import Scope

_STOPPED_REASONS: dict[str, str] = {
    "near_cap": "本月用量快到上限，主动的工作和查证先停下，你交代的事照常办",
    "over_cap": "本月用量已超上限，主动的工作和查证先停下，你交代的事照常办",
}


def state_of(*, spent_usd: Decimal, spent_tokens: int, cap: Cap | None) -> BudgetState:
    """按上限的单位（美元或 token）判定状态：没上限正常；到上限超，到提醒比例近。"""
    if cap is None:
        return "normal"
    spent = spent_usd if cap.unit == "usd" else spent_tokens
    if spent >= cap.amount:
        return "over_cap"
    if spent >= cap.amount * cap.near_ratio:
        return "near_cap"
    return "normal"


class MonthlyBudget:
    """按账本里本月用量放行：``near_cap`` 起停主动工作与查证，主人交代的事永远不停。"""

    def __init__(self, ledger: UsageLedger) -> None:
        """依赖用量账本。"""
        self._ledger = ledger

    async def admit(self, scope: Scope, purpose: UsagePurpose) -> BudgetVerdict:
        """按用途与本月状态给结论，理由写给主人看。"""
        state = await self._ledger.state(scope)
        if state != "normal" and purpose in STOPPED_NEAR_CAP:
            return BudgetVerdict(False, state, _STOPPED_REASONS[state])
        reason = "用量正常" if state == "normal" else "这类用途不受用量上限影响"
        return BudgetVerdict(True, state, reason)

    async def state(self, scope: Scope) -> BudgetState:
        """本月用量的状态。"""
        return await self._ledger.state(scope)
