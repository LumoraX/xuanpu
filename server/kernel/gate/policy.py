"""闸门判定表 R0–R9 的纯函数（规范第 7.1 节）。

不碰 IO、不存状态：R0 需要的「上一次结果不明」与 R7 需要的预算结论都由调用方查好、
放进 ``PolicyContext`` 传进来。按 R0 到 R9 取第一条命中的；第一版没有 ``confirm``。
"""

from __future__ import annotations

from dataclasses import dataclass
from typing import TYPE_CHECKING, Literal

from server.kernel.gate.ports import EffectClass, GateRequest, Origin

if TYPE_CHECKING:
    from collections.abc import Iterable

    from server.kernel.models.ports import BudgetVerdict
    from server.kernel.scope import Label

Rule = Literal["R0", "R1", "R2", "R3", "R4", "R5", "R6", "R7", "R8", "R9"]
"""判定表的规则号。"""

R0_REASON = "上一次结果还不清楚，等你看过再办"
R1_REASON = "外面读来的内容不能改动已有的东西、魂、授权和设置"
R2_REASON = "这件事只是外面读来的内容提出来的，你没交代过，我不去办"
R3_REASON = "主人自己的地盘"
R3_EXTERNAL_REASON = "外来内容新建的记录标为待核实"
R4_REASON = "只发给你自己"
R5_REASON = "第一版不替主人对外发送，邀请已拟好请主人自己发"
R6_REASON = "第一版不替主人动钱、审批或答应别人"
R7_NO_PURPOSE = "调模型或搜索没说用途，闸门问不了预算"
R8_REASON = "读来的结果标为外部内容"
R9_REASON = "闸门不认识这类动作"

_HOLD_BY_OWNER = frozenset({EffectClass.MONEY, EffectClass.APPROVAL, EffectClass.COMMITMENT})
_METERED = frozenset({EffectClass.MODEL_CALL, EffectClass.SEARCH})
_EXTERNAL_OK = frozenset({EffectClass.OWNER_DOMAIN, EffectClass.READ_EXTERNAL})


@dataclass(frozen=True)
class Verdict:
    """一次判定：命中的规则、结论与理由。"""

    rule: Rule
    verdict: Literal["allow", "confirm", "deny"]
    reason: str


@dataclass(frozen=True)
class PolicyContext:
    """判定所需的外部事实：R0 的「结果不明」与 R7 的预算结论。"""

    pending_unknown: bool
    budget: BudgetVerdict | None = None


def is_tainted(labels: Iterable[Label]) -> bool:
    """标签里是否有外部内容。"""
    return any(label.trust == "external" for label in labels)


def _static(request: GateRequest) -> Verdict | None:
    """R1–R6、R8：不需要外部事实的规则；都不命中返回 None。"""
    effect = request.effect
    tainted = is_tainted(request.input_labels)
    if tainted and (request.change in ("modify", "delete") or request.touches):
        return Verdict("R1", "deny", R1_REASON)
    if request.origin == Origin.EXTERNAL_DERIVED and effect not in _EXTERNAL_OK:
        return Verdict("R2", "deny", R2_REASON)
    if effect == EffectClass.OWNER_DOMAIN:
        return Verdict("R3", "allow", R3_EXTERNAL_REASON if tainted else R3_REASON)
    if effect == EffectClass.OUTWARD:
        if request.target == "self":
            return Verdict("R4", "allow", R4_REASON)
        return Verdict("R5", "deny", R5_REASON)
    if effect in _HOLD_BY_OWNER:
        return Verdict("R6", "deny", R6_REASON)
    if effect == EffectClass.READ_EXTERNAL:
        return Verdict("R8", "allow", R8_REASON)
    return None


def needs_budget(request: GateRequest, *, pending_unknown: bool) -> bool:
    """判定会不会走到 R7 并需要问预算：R0–R6、R8 都不命中，且是调模型或搜索、有用途。"""
    if pending_unknown or _static(request) is not None:
        return False
    return request.effect in _METERED and request.purpose is not None


def judge(request: GateRequest, ctx: PolicyContext) -> Verdict:
    """R0 到 R9 取第一条命中的。

    Raises:
        ValueError: 走到 R7 且有用途，却没带预算结论（调用方的错）。
    """
    if ctx.pending_unknown:
        return Verdict("R0", "deny", R0_REASON)
    static = _static(request)
    if static is not None:
        return static
    if request.effect in _METERED:
        if request.purpose is None:
            return Verdict("R7", "deny", R7_NO_PURPOSE)
        if ctx.budget is None:
            raise ValueError("判定走到 R7（预算）却没带预算结论：调用方应先问预算")
        return Verdict("R7", "allow" if ctx.budget.allowed else "deny", ctx.budget.reason)
    return Verdict("R9", "deny", R9_REASON)
