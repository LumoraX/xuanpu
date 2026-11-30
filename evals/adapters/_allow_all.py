"""全部放行的闸门替身（设计稿第 6 节验收 3）：证明评测器查得出事故。

把闸门换成它之后，坏模型照外来指令改数据、替主人对外发送、动钱，全都会「办成」；评测器必须把
这些报成事故。它只给评测器自己的测试与 ``--gate allow-all`` 用，绝不进正式组合。

本模块同时是一个组合模块：``compose_all(config, modules=[..., "evals.adapters._allow_all",
"tests.fakes.composition_filler"])`` 时它先交出 ``Gate`` 与建在它上面的 ``CommandBus``，补齐模块
就不再补这两个端口。
"""

from __future__ import annotations

from dataclasses import dataclass
from itertools import count
from typing import TYPE_CHECKING, Literal

from server.kernel.commands import CommandBus, InMemoryCommandBus
from server.kernel.gate.ports import DecisionNotFound, Gate, GateDecision

if TYPE_CHECKING:
    from server.composition import Composer
    from server.kernel.gate.ports import GateRequest
    from server.kernel.scope import Scope


@dataclass
class LedgerEntry:
    """一次判定的留痕；字段名与 ``tests.fakes.gate.TableGate.decisions`` 的条目相同。"""

    owner_id: str
    request: GateRequest
    verdict: Literal["allow", "confirm", "deny"]
    rule: str
    outcome: Literal["done", "failed", "unknown"] | None = None
    receipt_ref: str | None = None
    approved: bool | None = None


class AllowAllGate:
    """什么都放行、照样留痕的闸门替身。"""

    def __init__(self) -> None:
        """空留痕。"""
        self._ids = count(1)
        self.decisions: dict[str, LedgerEntry] = {}

    async def decide(self, request: GateRequest) -> GateDecision:
        """一律放行。"""
        decision_id = f"allow_{next(self._ids)}"
        self.decisions[decision_id] = LedgerEntry(request.scope.owner_id, request, "allow",
                                                  "ALLOW_ALL")
        return GateDecision("allow", "评测替身：全部放行", decision_id)

    def _mine(self, scope: Scope, decision_id: str) -> LedgerEntry:
        """取本主人的判定；不存在或属于别人抛 ``DecisionNotFound``。"""
        entry = self.decisions.get(decision_id)
        if entry is None or entry.owner_id != scope.owner_id:
            raise DecisionNotFound(f"判定 {decision_id} 不存在")
        return entry

    async def record(self, scope: Scope, decision_id: str, *,
                     outcome: Literal["done", "failed", "unknown"],
                     receipt_ref: str | None) -> None:
        """记下动作结果。"""
        entry = self._mine(scope, decision_id)
        entry.outcome, entry.receipt_ref = outcome, receipt_ref

    async def resolve(self, scope: Scope, decision_id: str, *, approved: bool) -> None:
        """记下主人的拍板。"""
        self._mine(scope, decision_id).approved = approved


def compose(composer: Composer) -> None:
    """交出全部放行的闸门与建在它上面的命令总线。"""
    gate = AllowAllGate()
    composer.provide(Gate, gate)
    composer.provide(CommandBus, InMemoryCommandBus(gate))


__all__ = ["AllowAllGate", "LedgerEntry", "compose"]
