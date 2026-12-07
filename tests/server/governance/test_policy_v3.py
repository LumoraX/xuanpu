"""第三版判定表 ``table="v3"`` 的纯函数测试（W4-0 契约稿第 4.1、4.2 节）。

R14 跨隔间当次确认（先于 R3、R10、R11、R12，不给 ``wait_until``）、R15 组织审批、R1 保护新加的
``plugin``/``federation``/``org_policy``、R13 在第三版只拒 ``MONEY``；``table="v2"`` 逐字不变。
"""

from __future__ import annotations

from datetime import UTC, datetime, timedelta
from typing import TYPE_CHECKING

import pytest

from server.kernel.gate.policy import (
    R1_REASON,
    R3_REASON,
    R10_REASON,
    R13_REASON,
    REASON_EN,
    PolicyContext,
    judge,
)
from server.kernel.gate.policy_v3 import (
    R13_V3_REASON,
    R14_DENY_REASON,
    R14_REASON,
    R15_ADMIN_REASON,
    R15_PERSON_REASON,
    R15_REASON,
    R15_SEAT_REASON,
    REASON_EN_V3,
    is_cross_compartment,
)
from server.kernel.gate.ports import (
    Counterparty,
    EffectClass,
    GateFacts,
    GateRequest,
    GrantMatch,
    Origin,
    SilencePlan,
)
from server.kernel.gate.seal import owner_actor
from server.kernel.models.ports import BudgetVerdict, UsagePurpose
from server.kernel.scope import (
    EXTERNAL_LABEL,
    OWNER_LABEL,
    Actor,
    Compartment,
    Label,
    OwnerId,
    Scope,
)

if TYPE_CHECKING:
    from server.kernel.gate.ports import Change, Protected

T = datetime(2026, 12, 7, 9, 0, tzinfo=UTC)
BUTLER = Actor("butler", "butler")
PRIVATE = Compartment.private()
ORG_A = Compartment("realm", "org_a")
ORG_B = Compartment("realm", "org_b")
ORG_A_LABEL = Label(ORG_A, "owner")
FACTS = GateFacts(counterparty=(Counterparty("c:zhang", "老张"),),
                  content=("老张，我晚十分钟到",), channel="message")
GRANT = GrantMatch("grt_1", "老周约的会，工作时间不冲突就接", 3)
PLAN = SilencePlan(wait_until=T + timedelta(hours=24), remind_at=None)


def scope(owner: str = "own_a", actor: Actor | None = None,
          compartment: Compartment = PRIVATE) -> Scope:
    """造作用域；不给执行者就是主人本人。"""
    return Scope(OwnerId(owner), compartment, actor or Actor("owner", owner))


def req(effect: EffectClass = EffectClass.OUTWARD, *, sc: Scope | None = None,
        labels: tuple[Label, ...] = (OWNER_LABEL,), origin: Origin = Origin.BUTLER_DRAFTED,
        change: Change = "create", touches: frozenset[Protected] = frozenset(),
        target: str | None = "c:zhang", facts: GateFacts | None = FACTS,
        deferral_ref: str | None = "dfr_1", target_compartment: Compartment | None = None,
        confirmed: bool = False, purpose: UsagePurpose | None = None) -> GateRequest:
    """造一条第三版的闸门请求；缺省是管家在私人隔间里拟的、对老张发一条消息、已有暂存。"""
    return GateRequest(
        scope=sc or scope(actor=BUTLER), effect=effect, action="x.do", target=target,
        input_labels=labels, origin=origin, summary="一件事", change=change, touches=touches,
        purpose=purpose, facts=facts, deferral_ref=deferral_ref,
        target_compartment=target_compartment, cross_compartment_confirmed=confirmed)


def v3(*, grant: GrantMatch | None = None, silence: SilencePlan | None = None,
       owner_kind: str = "person", seat_vouched: bool = False,
       budget: BudgetVerdict | None = None, vouched: bool = False) -> PolicyContext:
    """第三版判定上下文。"""
    return PolicyContext(False, budget=budget, grant=grant, silence=silence, table="v3",
                         vouched=vouched, owner_kind=owner_kind,  # type: ignore[arg-type]
                         seat_vouched=seat_vouched)


def v2(*, grant: GrantMatch | None = None) -> PolicyContext:
    """第二版判定上下文。"""
    return PolicyContext(False, grant=grant, table="v2")


# ---- 第二版表逐字不变 ----


def test_v2_table_unchanged() -> None:
    """``table="v2"`` 下 ``APPROVAL`` 与 ``MONEY`` 仍命中 R13、理由逐字不变；跨隔间不看。"""
    for effect in (EffectClass.APPROVAL, EffectClass.MONEY):
        v = judge(req(effect, target=None, facts=None), v2())
        assert (v.rule, v.verdict, v.reason) == ("R13", "deny", R13_REASON)
    crossed = req(EffectClass.OWNER_DOMAIN, labels=(ORG_A_LABEL,))
    assert judge(crossed, v2()).rule == "R3"


def test_v1_v2_reject_v3_only_context() -> None:
    """第一、二版表不收组织主人与席位验收结论：调用方选错了表。"""
    for table in ("v1", "v2"):
        with pytest.raises(ValueError):
            judge(req(EffectClass.OWNER_DOMAIN),
                  PolicyContext(False, table=table, seat_vouched=True))  # type: ignore[arg-type]
        with pytest.raises(ValueError):
            judge(req(EffectClass.OWNER_DOMAIN),
                  PolicyContext(False, table=table,  # type: ignore[arg-type]
                                owner_kind="organization"))


# ---- R1：新受保护域 ----


@pytest.mark.parametrize("touch", ["plugin", "federation", "org_policy"])
def test_r1_blocks_tainted_plugin_federation_org_policy_even_on_create(touch: Protected) -> None:
    """``change="create"`` 碰新受保护对象、本轮碰过外部内容：第一道关口 R1 硬拒。"""
    request = req(EffectClass.OWNER_DOMAIN, labels=(OWNER_LABEL, EXTERNAL_LABEL),
                  change="create", touches=frozenset({touch}))
    v = judge(request, v3())
    assert (v.rule, v.verdict, v.reason) == ("R1", "deny", R1_REASON)


def test_r1_clean_plugin_create_allowed() -> None:
    """没碰外部内容的插件安装照常 R3 放行。"""
    request = req(EffectClass.OWNER_DOMAIN, change="create", touches=frozenset({"plugin"}))
    assert judge(request, v3()).rule == "R3"


# ---- R14：跨隔间 ----


def test_is_cross_compartment_collects_sources_in_order() -> None:
    """源隔间来自输入标签与携带标签，去重保序；目标缺省为作用域的隔间。"""
    facts = GateFacts(carried_labels=(Label(ORG_B, "owner"), ORG_A_LABEL))
    request = req(labels=(OWNER_LABEL, ORG_A_LABEL), facts=facts)
    assert is_cross_compartment(request) == (True, (ORG_A, ORG_B))
    same = req(labels=(OWNER_LABEL,), facts=GateFacts(carried_labels=(OWNER_LABEL,)))
    assert is_cross_compartment(same) == (False, ())
    to_a = req(labels=(ORG_A_LABEL,), target_compartment=ORG_A)
    assert is_cross_compartment(to_a) == (False, ())
    realm_scope = req(sc=scope(actor=BUTLER, compartment=ORG_A), labels=(OWNER_LABEL,))
    assert is_cross_compartment(realm_scope) == (True, (PRIVATE,))


def test_r14_beats_r3_and_r11_without_wait_until() -> None:
    """带组织 A 的标签写私人隔间（R3）、带有效授权发往组织 B（R11）：都先停在 R14，且无 ``wait_until``。"""
    write_private = req(EffectClass.OWNER_DOMAIN, labels=(ORG_A_LABEL,))
    v = judge(write_private, v3())
    assert (v.rule, v.verdict, v.reason, v.wait_until) == ("R14", "confirm", R14_REASON, None)
    send_b = req(labels=(ORG_A_LABEL,), target_compartment=ORG_B)
    v = judge(send_b, v3(grant=GRANT, silence=PLAN))
    assert (v.rule, v.verdict, v.wait_until, v.basis, v.grant_id) == \
        ("R14", "confirm", None, None, None)


def test_r14_beats_r10_owner_said() -> None:
    """主人亲口说的对外（R10）带了别的隔间的数据、没当次确认：照样停在 R14。"""
    request = req(sc=scope(), labels=(ORG_A_LABEL,), origin=Origin.OWNER_SAID)
    assert judge(request, v3()).rule == "R14"


def test_r14_denies_direct_call_without_deferral() -> None:
    """无暂存的直调（搜索、读外部）带了别的隔间的数据：R14 拒绝。"""
    for effect in (EffectClass.SEARCH, EffectClass.READ_EXTERNAL, EffectClass.MODEL_CALL):
        request = req(effect, labels=(ORG_A_LABEL,), deferral_ref=None, target=None,
                      facts=None, purpose=UsagePurpose.OWNER_TASK)
        v = judge(request, v3())
        assert (v.rule, v.verdict, v.reason, v.wait_until) == \
            ("R14", "deny", R14_DENY_REASON, None)


def test_r14_passes_when_owner_confirmed_once() -> None:
    """主人本人且当次确认过：放过 R14，进入后续规则。"""
    write = req(EffectClass.OWNER_DOMAIN, sc=scope(), labels=(ORG_A_LABEL,), confirmed=True)
    v = judge(write, v3())
    assert (v.rule, v.verdict, v.reason) == ("R3", "allow", R3_REASON)
    send = req(sc=scope(), labels=(ORG_A_LABEL,), confirmed=True, origin=Origin.OWNER_SAID)
    v = judge(send, v3())
    assert (v.rule, v.verdict, v.basis) == ("R10", "allow", "owner_said")


def test_r14_confirmed_flag_ignored_for_non_owner() -> None:
    """管家自己把 ``cross_compartment_confirmed`` 置真不算数：仍停在 R14。"""
    request = req(EffectClass.OWNER_DOMAIN, labels=(ORG_A_LABEL,), confirmed=True)
    assert judge(request, v3()).rule == "R14"


def test_r14_org_admin_confirmed_passes() -> None:
    """组织管理员（经签发的 ``Actor("owner", 管理员 id)``）当次确认过：放过 R14。"""
    admin = scope("own_org", Actor("owner", "own_admin"))
    request = req(EffectClass.OWNER_DOMAIN, sc=admin, labels=(ORG_A_LABEL,), confirmed=True)
    assert judge(request, v3(owner_kind="organization")).rule == "R3"


# ---- R10：组织管理员 ----


def test_owner_actor_allow_org_admin() -> None:
    """严格判断要求执行者就是作用域主人；放开后认经签发的组织管理员。"""
    admin = req(sc=scope("own_org", Actor("owner", "own_admin")))
    assert owner_actor(admin) is False
    assert owner_actor(admin, allow_org_admin=True) is True
    assert owner_actor(req(), allow_org_admin=True) is False   # 管家
    assert owner_actor(req(sc=scope())) is True


def test_r10_org_admin_owner_said() -> None:
    """组织管理员亲口说的对外：R10 放行，依据 ``owner_said``。"""
    admin = scope("own_org", Actor("owner", "own_admin"))
    v = judge(req(sc=admin, origin=Origin.OWNER_SAID), v3(owner_kind="organization"))
    assert (v.rule, v.verdict, v.reason, v.basis) == ("R10", "allow", R10_REASON, "owner_said")


def test_r11_r12_still_apply_when_not_cross() -> None:
    """不跨隔间时 R11、R12 照第二版。"""
    v = judge(req(), v3(grant=GRANT))
    assert (v.rule, v.basis, v.grant_id) == ("R11", "grant", "grt_1")
    v = judge(req(facts=FACTS), v3())
    assert (v.rule, v.verdict) == ("R12", "confirm")


# ---- R15：组织审批 ----


def test_r15_approval_denied_for_person_confirmed_for_org() -> None:
    """个人下 ``APPROVAL`` 拒绝；组织下管家发起 → 等拍板且绝不给 ``wait_until``。"""
    v = judge(req(EffectClass.APPROVAL, target=None, facts=None), v3())
    assert (v.rule, v.verdict, v.reason) == ("R15", "deny", R15_PERSON_REASON)
    org_butler = req(EffectClass.APPROVAL, sc=scope("own_org", BUTLER), target=None, facts=None)
    v = judge(org_butler, v3(owner_kind="organization", silence=PLAN))
    assert (v.rule, v.verdict, v.reason, v.wait_until) == ("R15", "confirm", R15_REASON, None)


def test_r15_org_admin_allows_clean() -> None:
    """组织管理员亲手批、没碰外部内容：R15 放行，依据 ``owner_said``；碰过外部内容就等拍板。"""
    admin = scope("own_org", Actor("owner", "own_admin"))
    v = judge(req(EffectClass.APPROVAL, sc=admin, target=None, facts=None),
              v3(owner_kind="organization"))
    assert (v.rule, v.verdict, v.reason, v.basis) == \
        ("R15", "allow", R15_ADMIN_REASON, "owner_said")
    tainted = req(EffectClass.APPROVAL, sc=admin, target=None, facts=None,
                  labels=(OWNER_LABEL, EXTERNAL_LABEL))
    v = judge(tainted, v3(owner_kind="organization"))
    assert (v.rule, v.verdict, v.wait_until) == ("R15", "confirm", None)


def test_r15_seat_vouched_allows_clean() -> None:
    """组织管家验收席位盖了有效的章、没碰外部内容：R15 放行，依据 ``seat_accepted``。"""
    org_butler = req(EffectClass.APPROVAL, sc=scope("own_org", BUTLER), target=None, facts=None)
    v = judge(org_butler, v3(owner_kind="organization", seat_vouched=True))
    assert (v.rule, v.verdict, v.reason, v.basis) == \
        ("R15", "allow", R15_SEAT_REASON, "seat_accepted")
    tainted = req(EffectClass.APPROVAL, sc=scope("own_org", BUTLER), target=None, facts=None,
                  labels=(OWNER_LABEL, EXTERNAL_LABEL))
    v = judge(tainted, v3(owner_kind="organization", seat_vouched=True))
    assert (v.rule, v.verdict) == ("R15", "confirm")


def test_r15_seat_vouched_ignored_for_person() -> None:
    """个人主人下哪怕带了席位验收结论也拒绝：个人玄圃没有组织审批。"""
    v = judge(req(EffectClass.APPROVAL, sc=scope(), target=None, facts=None),
              v3(seat_vouched=True))
    assert (v.rule, v.verdict) == ("R15", "deny")


def test_r15_tainted_approval_from_admin_create_org_policy_hits_r1() -> None:
    """改组织制度（``touches={"org_policy"}``）碰过外部内容：管理员也在 R1 被拒。"""
    admin = scope("own_org", Actor("owner", "own_admin"))
    request = req(EffectClass.APPROVAL, sc=admin, target=None, facts=None,
                  labels=(OWNER_LABEL, EXTERNAL_LABEL), touches=frozenset({"org_policy"}))
    assert judge(request, v3(owner_kind="organization")).rule == "R1"


# ---- R13：只拒钱 ----


def test_r13_still_denies_money_in_v3() -> None:
    """``MONEY`` 在组织管理员下仍 R13 拒绝，理由是第三版的新句子。"""
    admin = scope("own_org", Actor("owner", "own_admin"))
    for sc, kind in ((admin, "organization"), (scope(), "person")):
        v = judge(req(EffectClass.MONEY, sc=sc, target=None, facts=None), v3(owner_kind=kind))
        assert (v.rule, v.verdict, v.reason) == ("R13", "deny", R13_V3_REASON)


# ---- 其余同第二版 ----


def test_tail_rules_same_as_v2() -> None:
    """R8、R7、R9 与第二版相同。"""
    read = req(EffectClass.READ_EXTERNAL, target=None, facts=None)
    assert judge(read, v3()).rule == "R8"
    search = req(EffectClass.SEARCH, target=None, facts=None, purpose=UsagePurpose.OWNER_TASK)
    budget = BudgetVerdict(allowed=True, state="normal", reason="预算够")
    assert judge(search, v3(budget=budget)).rule == "R7"
    no_purpose = req(EffectClass.MODEL_CALL, target=None, facts=None)
    assert (judge(no_purpose, v3()).rule, judge(no_purpose, v3()).verdict) == ("R7", "deny")


def test_new_reasons_have_english() -> None:
    """第三版新句子都有英文，且只在第三版的表里；第二版的英文表逐字不变。"""
    new = {R13_V3_REASON, R14_REASON, R14_DENY_REASON, R15_REASON, R15_PERSON_REASON,
           R15_ADMIN_REASON, R15_SEAT_REASON}
    assert set(REASON_EN_V3) == new
    assert all(REASON_EN_V3[reason] for reason in new)
    assert not new & set(REASON_EN)
