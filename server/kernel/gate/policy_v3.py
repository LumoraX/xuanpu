"""第三版闸门判定表 ``table="v3"`` 的纯函数（W4-0 契约稿第 4.2 节）。

按 R0 → R1 → R2 → R14 → R3 → R4 → R10 → R11 → R12 → R15 → R13 → R8 → R7 → R9 取第一条命中的：

- **R14 跨隔间**：输入标签（含 ``facts.carried_labels``）里有别的隔间的数据，又不是「主人本人（或组织
  管理员）当次确认过」——有暂存（命令总线派发）就等主人当次确认、**绝不给** ``wait_until``，没暂存
  （直调）就拒。它排在 R3、R10、R11、R12 之前：长期授权、写本地都绕不过去。
- **R15 组织审批**（``EffectClass.APPROVAL``）：个人主人下拒；组织主人下管理员亲手批且没染外来放行
  （``owner_said``），席位验收章验过且没染外来放行（``seat_accepted``），其余等负责席位或管理员拍板，
  **绝不给** ``wait_until``。
- **R13** 在第三版只拒 ``MONEY``。

R1、R2、R3、R4、R10–R12、R8、R7、R9 的条件与理由同第二版（T 同样看 ``facts.carried_labels``），
只是 R10 认经签发的组织管理员为主人本人。和第二版一样不碰 IO：组织主人与否、席位章验没验过都由
调用方查好放进 ``PolicyContext``。
"""

from __future__ import annotations

from types import MappingProxyType
from typing import TYPE_CHECKING

from server.kernel.gate.policy import (
    R0_REASON,
    R8_REASON,
    PolicyContext,
    Verdict,
    _metered_or_unknown,
    _oc_verdict,
    _shared_head,
    _tainted_v2,
    is_oc,
)
from server.kernel.gate.ports import EffectClass
from server.kernel.gate.seal import is_cross_compartment, owner_actor

if TYPE_CHECKING:
    from collections.abc import Mapping

    from server.kernel.gate.ports import GateRequest
    from server.kernel.scope import Compartment

# 第三版的理由（契约稿第 4.2 节表；表里没写的三句见契约稿第 14 节变更记录）
R13_V3_REASON = "付款功能还没有开放，这件事不能办"
R14_REASON = "这件事要把别的隔间的内容带过去，要你当次确认"
R14_DENY_REASON = "这件事要把别的隔间的内容带过去，这条路上停不下来等你确认，不办"
R15_REASON = "这件组织审批要负责席位或管理员拍板"
R15_PERSON_REASON = "个人玄圃没有组织审批"
R15_ADMIN_REASON = "组织管理员亲手批的"
R15_SEAT_REASON = "负责席位已经验收"

REASON_EN_V3: Mapping[str, str] = MappingProxyType({
    R13_V3_REASON: "Payments aren't available yet, so this can't be done",
    R14_REASON: "This would carry content from another compartment, so you need to confirm it this once",
    R14_DENY_REASON: ("This would carry content from another compartment and can't pause for "
                      "your confirmation, so it won't be done"),
    R15_REASON: "This organizational approval needs the responsible seat or the admin to decide",
    R15_PERSON_REASON: "A personal Xuanpu has no organizational approvals",
    R15_ADMIN_REASON: "Approved by the organization admin in person",
    R15_SEAT_REASON: "Accepted by the responsible seat",
})
"""第三版新句子的英文（第二版的在 ``policy.REASON_EN``，那张表逐字不变）。"""


def format_compartment(compartment: Compartment) -> str:
    """把隔间写成契约约定的字串：``private`` 或 ``realm:<realm_id>``。"""
    if compartment.kind == "private":
        return "private"
    return f"realm:{compartment.realm_id}"


def will_hit_r14(request: GateRequest) -> bool:
    """第三版下这份请求是否会在 R14 停住（真时不必再问预算、长期授权与久不回）。"""
    return _cross_compartment(request) is not None


def _cross_compartment(request: GateRequest) -> Verdict | None:
    """R14：跨隔间且不是主人本人当次确认过的，有暂存等确认（无 ``wait_until``）、无暂存拒；否则 None。"""
    crossed, _sources = is_cross_compartment(request)
    if not crossed:
        return None
    if owner_actor(request, allow_org_admin=True) and request.cross_compartment_confirmed:
        return None
    if request.deferral_ref:
        return Verdict("R14", "confirm", R14_REASON)
    return Verdict("R14", "deny", R14_DENY_REASON)


def _approval(request: GateRequest, ctx: PolicyContext) -> Verdict:
    """R15：组织内的审批；个人主人下拒，组织下管理员或验过的席位章放行，其余等拍板（无 ``wait_until``）。"""
    if ctx.owner_kind != "organization":
        return Verdict("R15", "deny", R15_PERSON_REASON)
    tainted = _tainted_v2(request)
    if not tainted and owner_actor(request, allow_org_admin=True):
        return Verdict("R15", "allow", R15_ADMIN_REASON, basis="owner_said")
    if not tainted and ctx.seat_vouched:
        return Verdict("R15", "allow", R15_SEAT_REASON, basis="seat_accepted")
    return Verdict("R15", "confirm", R15_REASON)


def judge_v3(request: GateRequest, ctx: PolicyContext) -> Verdict:
    """第三版：R0 → R1 → R2 → R14 → R3 → R4 → R10–R12（OC）→ R15 → R13 → R8 → R7 → R9。

    Raises:
        ValueError: 走到 R7 且有用途，却没带预算结论（调用方的错）。
    """
    if ctx.pending_unknown:
        return Verdict("R0", "deny", R0_REASON)
    head = _shared_head(request)
    # R1、R2 先于 R14；R3、R4 排在 R14 之后
    if head is not None and head.rule in ("R1", "R2"):
        return head
    crossed = _cross_compartment(request)
    if crossed is not None:
        return crossed
    if head is not None:
        return head
    if is_oc(request):
        return _oc_verdict(request, ctx)
    if request.effect == EffectClass.APPROVAL:
        return _approval(request, ctx)
    if request.effect == EffectClass.MONEY:
        return Verdict("R13", "deny", R13_V3_REASON)
    if request.effect == EffectClass.READ_EXTERNAL:
        return Verdict("R8", "allow", R8_REASON)
    return _metered_or_unknown(request, ctx)


__all__ = [
    "REASON_EN_V3", "R13_V3_REASON", "R14_DENY_REASON", "R14_REASON", "R15_ADMIN_REASON",
    "R15_PERSON_REASON", "R15_REASON", "R15_SEAT_REASON", "format_compartment",
    "is_cross_compartment", "judge_v3", "will_hit_r14",
]
