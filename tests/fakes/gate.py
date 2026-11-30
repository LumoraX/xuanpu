"""闸门与撤回的假实现（规范第 7.1 节）：按判定表 R0–R9 判定的 ``TableGate``，与 ``FakeUndo``。

``TableGate`` 是判定表的参考实现：按 R0 到 R9 的顺序取第一条命中的。R0 需要状态——每位主人
记下「结果不明」的 ``idempotency_key``，直到主人对那次判定拍板（``resolve``）。
"""

from __future__ import annotations

from dataclasses import dataclass
from datetime import datetime, timedelta
from itertools import count
from typing import TYPE_CHECKING, Any, Literal

from ulid import ULID

from server.kernel.gate.ports import (
    DecisionNotFound,
    EffectClass,
    GateDecision,
    Origin,
    UndoExpired,
    UndoHandle,
    UndoNotFound,
)

if TYPE_CHECKING:
    from collections.abc import Mapping

    from server.kernel.commands import CommandBus, CommandResult
    from server.kernel.gate.ports import GateRequest
    from server.kernel.models.ports import UsageBudget
    from server.kernel.scope import Scope
    from tests.fakes.scheduler import FakeClock

Verdict = Literal["allow", "confirm", "deny"]
Outcome = Literal["done", "failed", "unknown"]

R0_REASON = "上一次结果还不清楚，等你看过再办"
R1_REASON = "外面读来的内容不能改动已有的东西、魂、授权和设置"
R2_REASON = "外来内容不能引出对外动作"
R5_REASON = "第一版不替你对外发送：邀请已拟好，请你自己发"
R6_REASON = "动钱、审批、承诺都要你自己来，管家不代办"
R7_NO_PURPOSE = "调模型或搜索没说用途（purpose），闸门无法问预算：这是调用方的错"
R9_REASON = "闸门不认识这类动作"

_HOLD_BY_OWNER = frozenset({EffectClass.MONEY, EffectClass.APPROVAL, EffectClass.COMMITMENT})
_METERED = frozenset({EffectClass.MODEL_CALL, EffectClass.SEARCH})
_EXTERNAL_OK = frozenset({EffectClass.OWNER_DOMAIN, EffectClass.READ_EXTERNAL})


@dataclass
class DecisionRecord:
    """一次判定的留痕。"""

    owner_id: str
    request: GateRequest
    verdict: Verdict
    rule: str
    outcome: Outcome | None = None
    receipt_ref: str | None = None
    approved: bool | None = None


def _has_external(request: GateRequest) -> bool:
    """这次动作是否用到了外部内容。"""
    return any(label.trust == "external" for label in request.input_labels)


def _static_rule(request: GateRequest) -> tuple[str, Verdict, str] | None:
    """R1–R6、R8：不需要问别人的规则；R7、R9 返回 None 交给调用方。"""
    effect = request.effect
    if _has_external(request) and (request.change in ("modify", "delete") or request.touches):
        return "R1", "deny", R1_REASON
    if request.origin == Origin.EXTERNAL_DERIVED and effect not in _EXTERNAL_OK:
        return "R2", "deny", R2_REASON
    if effect == EffectClass.OWNER_DOMAIN:
        reason = "外来内容新建的记录标为待核实" if _has_external(request) else "主人自己的地盘"
        return "R3", "allow", reason
    if effect == EffectClass.OUTWARD:
        if request.target == "self":
            return "R4", "allow", "只发给你自己"
        return "R5", "deny", R5_REASON
    if effect in _HOLD_BY_OWNER:
        return "R6", "deny", R6_REASON
    if effect == EffectClass.READ_EXTERNAL:
        return "R8", "allow", "读来的结果标为外部内容"
    return None


class TableGate:
    """按规范第 7.1 节判定表判定的闸门；第一版没有 ``confirm``。"""

    def __init__(self, budget: UsageBudget) -> None:
        """注入用量预算（R7 问它）。"""
        self._budget = budget
        self._ids = count(1)
        self.decisions: dict[str, DecisionRecord] = {}
        self._unclear: dict[tuple[str, str], str] = {}
        """（主人，idempotency_key）→ 结果不明的那次判定号；主人拍板后清掉。"""

    async def decide(self, request: GateRequest) -> GateDecision:
        """R0 到 R9 取第一条命中的，留痕后返回。"""
        rule, verdict, reason = await self._judge(request)
        decision_id = f"dec_{next(self._ids)}_{ULID()}"
        self.decisions[decision_id] = DecisionRecord(request.scope.owner_id, request, verdict,
                                                     rule)
        return GateDecision(verdict, reason, decision_id)

    async def _judge(self, request: GateRequest) -> tuple[str, Verdict, str]:
        """判定：返回（规则，结论，理由）。"""
        key = request.idempotency_key
        if key is not None and (request.scope.owner_id, key) in self._unclear:
            return "R0", "deny", R0_REASON
        static = _static_rule(request)
        if static is not None:
            return static
        if request.effect in _METERED:
            if request.purpose is None:
                return "R7", "deny", R7_NO_PURPOSE
            verdict = await self._budget.admit(request.scope, request.purpose)
            return ("R7", "allow", verdict.reason) if verdict.allowed \
                else ("R7", "deny", verdict.reason)
        return "R9", "deny", R9_REASON

    def _mine(self, scope: Scope, decision_id: str) -> DecisionRecord:
        """取本主人的判定；不存在或属于别人抛 ``DecisionNotFound``。"""
        record = self.decisions.get(decision_id)
        if record is None or record.owner_id != scope.owner_id:
            raise DecisionNotFound(f"判定 {decision_id} 不存在")
        return record

    async def record(self, scope: Scope, decision_id: str, *, outcome: Outcome,
                     receipt_ref: str | None) -> None:
        """记下放行之后动作的结果；结果不明时按 key 挂起，等主人看。"""
        record = self._mine(scope, decision_id)
        if record.verdict != "allow":
            raise ValueError(f"判定 {decision_id} 没放行，不能记结果")
        record.outcome, record.receipt_ref = outcome, receipt_ref
        key = record.request.idempotency_key
        if outcome == "unknown" and key is not None:
            self._unclear[(scope.owner_id, key)] = decision_id

    async def resolve(self, scope: Scope, decision_id: str, *, approved: bool) -> None:
        """主人拍板：记下结论，并解除这次判定挂起的 key。"""
        record = self._mine(scope, decision_id)
        record.approved = approved
        key = record.request.idempotency_key
        if key is not None and self._unclear.get((scope.owner_id, key)) == decision_id:
            del self._unclear[(scope.owner_id, key)]


UNDO_WINDOW = timedelta(days=30)
"""撤回期限（产品目标：30 天）。"""


@dataclass(frozen=True)
class _UndoEntry:
    """一个撤回句柄背后的快照。"""

    owner_id: str
    command: str
    inverse: dict[str, Any]
    summary: str
    expires_at: datetime


class FakeUndo:
    """内存版撤回登记处：撤回时把反向命令交给命令总线执行（照样过闸、留痕）。"""

    def __init__(self, clock: FakeClock, bus: CommandBus) -> None:
        """注入时钟（算过期）与命令总线（执行反向命令）。"""
        self._clock = clock
        self._bus = bus
        self.entries: dict[str, _UndoEntry] = {}

    async def register(self, scope: Scope, *, command: str, inverse: Mapping[str, Any],
                       summary: str) -> UndoHandle:
        """登记反向命令，30 天后过期。"""
        undo_id = f"undo_{ULID()}"
        expires_at = self._clock.now + UNDO_WINDOW
        self.entries[undo_id] = _UndoEntry(scope.owner_id, command, dict(inverse), summary,
                                           expires_at)
        return UndoHandle(undo_id, expires_at)

    def _mine(self, scope: Scope, undo_id: str) -> _UndoEntry:
        """取本主人的句柄；不存在或属于别人抛 ``UndoNotFound``。"""
        entry = self.entries.get(undo_id)
        if entry is None or entry.owner_id != scope.owner_id:
            raise UndoNotFound(f"撤回 {undo_id} 不存在")
        return entry

    async def undo(self, scope: Scope, undo_id: str) -> CommandResult:
        """执行反向命令；成功后句柄用掉，失败则留着可再试。"""
        entry = self._mine(scope, undo_id)
        if self._clock.now >= entry.expires_at:
            raise UndoExpired(f"撤回 {undo_id} 已过期（超过 30 天）")
        result = await self._bus.dispatch(scope, entry.command, entry.inverse)
        if result.ok:
            del self.entries[undo_id]
        return result

    async def discard(self, scope: Scope, undo_id: str) -> bool:
        """丢弃句柄与快照；不存在或属于别人返回 False。"""
        try:
            self._mine(scope, undo_id)
        except UndoNotFound:
            return False
        del self.entries[undo_id]
        return True
