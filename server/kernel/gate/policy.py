"""闸门判定表的纯函数：第一版 R0–R9（规范第 7.1 节），第二版加 R10–R13（W3-0 契约稿第 3.2 节）。

不碰 IO、不存状态：R0 需要的「上一次结果不明」、R7 需要的预算结论、R11 需要的长期授权、R12 需要的
久不回规划、R10 需要的「戳验过没有」都由调用方查好，放进 ``PolicyContext`` 传进来。``ctx.table``
选表：``"v1"`` 按 R0 到 R9 取第一条命中的，与第二版合并前逐字相同（没有 ``confirm``）；``"v2"`` 按
R0 → R1 → R2 → R3 → R4 → R10 → R11 → R12 → R13 → R7 → R8 → R9 取第一条命中的，R5、R6 不再命中；
``"v3"``（W4-0 契约稿第 4.2 节）在 ``server.kernel.gate.policy_v3``：R0 → R1 → R2 → R14 → R3 → R4 →
R10 → R11 → R12 → R15 → R13（只拒钱）→ R8 → R7 → R9。
"""

from __future__ import annotations

from dataclasses import dataclass
from types import MappingProxyType
from typing import TYPE_CHECKING, Literal

from server.kernel.gate.ports import Basis, EffectClass, GateRequest, Origin
from server.kernel.gate.seal import owner_actor as owner_actor  # 转出：R10 与验戳共用

if TYPE_CHECKING:
    from collections.abc import Iterable, Mapping
    from datetime import datetime

    from server.kernel.gate.ports import GrantMatch, SilencePlan
    from server.kernel.models.ports import BudgetVerdict
    from server.kernel.owner.domain import OwnerKind
    from server.kernel.scope import Label

Rule = Literal["R0", "R1", "R2", "R3", "R4", "R5", "R6", "R7", "R8", "R9", "R10", "R11", "R12",
               "R13", "R14", "R15"]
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

# 第二版（契约稿第 3.2 节表，逐字）
R10_REASON = "你亲口说了发什么、发给谁"
R11_PREFIX = "按你给的长期授权："
"""R11 的理由 = 前缀 + ``GrantMatch.summary``。"""
R12_REASON = "要先给你看过再办"
R12_TAINTED_REASON = "这件事碰过外面读来的内容，要你看过再办"
R13_REASON = "付款与组织审批还没有，这件事不能办"

REASON_EN: Mapping[str, str] = MappingProxyType({
    R10_REASON: "You said exactly what to send and to whom",
    R11_PREFIX: "Per your standing grant: ",
    R12_REASON: "I'll show you before doing this",
    R12_TAINTED_REASON: "This touched content read from outside, so you need to see it first",
    R13_REASON: "Payments and organizational approvals aren't available yet",
})
"""第二版五句理由的英文（第一版理由不加英文）；R11 的英文同样是前缀，后接授权摘要。
第三版新句子的英文在 ``policy_v3.REASON_EN_V3``。"""

OC_EFFECTS = frozenset({EffectClass.OUTWARD, EffectClass.COMMITMENT})
"""对外与承诺（OC）：第二版 R10–R12 只管这两类。"""

_HOLD_BY_OWNER = frozenset({EffectClass.MONEY, EffectClass.APPROVAL, EffectClass.COMMITMENT})
_METERED = frozenset({EffectClass.MODEL_CALL, EffectClass.SEARCH})
_EXTERNAL_OK = frozenset({EffectClass.OWNER_DOMAIN, EffectClass.READ_EXTERNAL})
_NOT_GRANTABLE = frozenset({EffectClass.MONEY, EffectClass.APPROVAL})


@dataclass(frozen=True)
class Verdict:
    """一次判定：命中的规则、结论与理由。

    第二版追加：``basis`` 是放行的依据，``grant_id`` 是 R11 用到的授权号，``wait_until`` 是 R12
    「能等」时等到几点；第一版判定这三项都为空。
    """

    rule: Rule
    verdict: Literal["allow", "confirm", "deny"]
    reason: str
    basis: Basis | None = None
    grant_id: str | None = None
    wait_until: datetime | None = None


@dataclass(frozen=True)
class PolicyContext:
    """判定所需的外部事实。

    Attributes:
        pending_unknown: R0：上一次结果不明。
        budget: R7 的预算结论。
        grant: R11：命中的长期授权（只有第二版）。
        silence: R12：久不回的规划（只有第二版）。
        table: 用哪张判定表。
        vouched: 闸门验过 ``owner_seal``（``screen_owner_said`` 交回的真假）；R10 的非主人分支
            只认它（只有第二版）。
        owner_kind: 作用域主人是个人还是组织；R15 按它分（只有第三版）。
        seat_vouched: 闸门验过 ``seat_seal``；R15 的席位验收分支只认它（只有第三版）。
    """

    pending_unknown: bool
    budget: BudgetVerdict | None = None
    grant: GrantMatch | None = None
    silence: SilencePlan | None = None
    table: Literal["v1", "v2", "v3"] = "v1"
    vouched: bool = False
    owner_kind: OwnerKind = "person"
    seat_vouched: bool = False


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
    """按 ``ctx.table`` 选表，取第一条命中的。

    Raises:
        ValueError: 走到 R7 且有用途，却没带预算结论；``table="v1"`` 却带了 ``grant``、``silence``
            或 ``vouched``；``table`` 是 ``"v1"``、``"v2"`` 却带了组织主人或席位验收结论；不认识的表
            （都是调用方的错）。
    """
    if ctx.table == "v3":
        # policy_v3 要用本模块的规则片段，本模块只在这里现取它，免得两模块互相导入成环
        from server.kernel.gate.policy_v3 import judge_v3
        return judge_v3(request, ctx)
    if ctx.seat_vouched or ctx.owner_kind != "person":
        raise ValueError("第一、二版判定表不收组织主人与席位验收结论：调用方选错了表")
    if ctx.table == "v1":
        if ctx.grant is not None or ctx.silence is not None or ctx.vouched:
            raise ValueError("第一版判定表不收长期授权、久不回规划与验戳结论：调用方选错了表")
        return _judge_v1(request, ctx)
    if ctx.table == "v2":
        return _judge_v2(request, ctx)
    raise ValueError(f"不认识的判定表：{ctx.table!r}")


def _metered_or_unknown(request: GateRequest, ctx: PolicyContext) -> Verdict:
    """R7（调模型、搜索问预算）与 R9（不认识的动作）：两张表共用。

    Raises:
        ValueError: 走到 R7 且有用途，却没带预算结论。
    """
    if request.effect in _METERED:
        if request.purpose is None:
            return Verdict("R7", "deny", R7_NO_PURPOSE)
        if ctx.budget is None:
            raise ValueError("判定走到 R7（预算）却没带预算结论：调用方应先问预算")
        return Verdict("R7", "allow" if ctx.budget.allowed else "deny", ctx.budget.reason)
    return Verdict("R9", "deny", R9_REASON)


def _judge_v1(request: GateRequest, ctx: PolicyContext) -> Verdict:
    """第一版：R0 到 R9 取第一条命中的（与第二版合并前逐字相同）。"""
    if ctx.pending_unknown:
        return Verdict("R0", "deny", R0_REASON)
    static = _static(request)
    if static is not None:
        return static
    return _metered_or_unknown(request, ctx)


# ---- 第二版（契约稿第 3.2 节） ----


def is_oc(request: GateRequest) -> bool:
    """效应是不是对外与承诺（``OC_EFFECTS``）。"""
    return request.effect in OC_EFFECTS


def _tainted_v2(request: GateRequest) -> bool:
    """第二版的 T：``input_labels`` 与 ``facts.carried_labels`` 里任一有外部内容。

    命令总线会把 ``carried_labels`` 并进 ``input_labels``，但直接调 ``Gate.decide`` 的路径不保证；
    两处都看只会更严。第一版表不看 ``facts``，不受影响。
    """
    if is_tainted(request.input_labels):
        return True
    return request.facts is not None and is_tainted(request.facts.carried_labels)


def _shared_head(request: GateRequest) -> Verdict | None:
    """第二版的 R1–R4：条件与理由同第一版（T 按 ``_tainted_v2`` 算）；都不命中返回 None。"""
    effect = request.effect
    tainted = _tainted_v2(request)
    if tainted and (request.change in ("modify", "delete") or request.touches):
        return Verdict("R1", "deny", R1_REASON)
    if request.origin == Origin.EXTERNAL_DERIVED and effect not in _EXTERNAL_OK:
        return Verdict("R2", "deny", R2_REASON)
    if effect == EffectClass.OWNER_DOMAIN:
        return Verdict("R3", "allow", R3_EXTERNAL_REASON if tainted else R3_REASON)
    if effect == EffectClass.OUTWARD and request.target == "self":
        return Verdict("R4", "allow", R4_REASON)
    return None


def _owner_said(request: GateRequest, *, vouched: bool, allow_org_admin: bool = False) -> bool:
    """R10 的条件：OC、``origin == OWNER_SAID``，并且执行者是主人本人；或执行者是管家、戳验过、
    没染外来、带着主人那条消息的 id。``allow_org_admin`` 只在第三版为真：组织管理员也算主人本人。"""
    if not is_oc(request) or request.origin != Origin.OWNER_SAID:
        return False
    if owner_actor(request, allow_org_admin=allow_org_admin):
        return True
    return (request.scope.actor.kind == "butler" and vouched
            and not _tainted_v2(request) and bool(request.evidence_ref))


def needs_grant(request: GateRequest, *, pending_unknown: bool,
                allow_org_admin: bool = False) -> bool:
    """判定会不会走到 R11 并需要问长期授权。

    不 pending、R1–R4 不命中、OC、R10 不命中、没染外来、``origin != EXTERNAL_DERIVED``。
    这里按闸门 ``screen_owner_said`` 之后的请求算：仍声称 ``OWNER_SAID`` 的管家请求视为戳已验过
    （闸门验不过的已被降级）；没经验戳就调的，至多少问一次授权、落到 R12，只会更保守。
    """
    if pending_unknown or _shared_head(request) is not None or not is_oc(request):
        return False
    if _owner_said(request, vouched=True, allow_org_admin=allow_org_admin):
        return False
    return not _tainted_v2(request) and request.origin != Origin.EXTERNAL_DERIVED


def needs_silence(request: GateRequest, *, pending_unknown: bool,
                  grant: GrantMatch | None, allow_org_admin: bool = False) -> bool:
    """「能等」：判 R12 时给不给 ``wait_until``，闸门要不要问久不回规划（唯一写法，开工前评审 R12）。

    五个条件全成立：① 会落到 R12（同 ``needs_grant`` 的前提，且 ``grant is None``）；② 没染外来；
    ③ ``origin != EXTERNAL_DERIVED``；④ ``facts`` 非空且 ``facts.answers is None``；
    ⑤ ``on_silence`` 非空。②③ 已含在 ``needs_grant`` 里。
    """
    if grant is not None or not needs_grant(request, pending_unknown=pending_unknown,
                                            allow_org_admin=allow_org_admin):
        return False
    facts = request.facts
    return facts is not None and facts.answers is None and request.on_silence is not None


def _oc_verdict(request: GateRequest, ctx: PolicyContext) -> Verdict:
    """OC 的 R10 → R11 → R12（R1–R4 已判过不命中）；第三版表认组织管理员为主人本人。"""
    if _owner_said(request, vouched=ctx.vouched, allow_org_admin=ctx.table == "v3"):
        return Verdict("R10", "allow", R10_REASON, basis="owner_said")
    tainted = _tainted_v2(request)
    if not tainted and ctx.grant is not None:
        return Verdict("R11", "allow", R11_PREFIX + ctx.grant.summary, basis="grant",
                       grant_id=ctx.grant.grant_id)
    # R12：判定当下永远是 confirm；「能等」的条件在这里再挡一次（开工前收口 C29）
    wait_until = None
    if ctx.silence is not None and needs_silence(
            request, pending_unknown=ctx.pending_unknown, grant=ctx.grant,
            allow_org_admin=ctx.table == "v3"):
        wait_until = ctx.silence.wait_until
    return Verdict("R12", "confirm", R12_TAINTED_REASON if tainted else R12_REASON,
                   wait_until=wait_until)


def _judge_v2(request: GateRequest, ctx: PolicyContext) -> Verdict:
    """第二版：R0 → R1–R4 → R10–R12（OC）→ R13 → R7 → R8 → R9。"""
    if ctx.pending_unknown:
        return Verdict("R0", "deny", R0_REASON)
    head = _shared_head(request)
    if head is not None:
        return head
    if is_oc(request):
        return _oc_verdict(request, ctx)
    if request.effect in _NOT_GRANTABLE:
        return Verdict("R13", "deny", R13_REASON)
    if request.effect == EffectClass.READ_EXTERNAL:
        return Verdict("R8", "allow", R8_REASON)
    return _metered_or_unknown(request, ctx)
