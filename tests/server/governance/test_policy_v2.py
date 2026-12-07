"""第二版判定表 R10–R13 的纯函数测试（W3-0 契约稿第 3.2 节）。"""

from __future__ import annotations

from dataclasses import replace
from datetime import UTC, datetime, timedelta
from typing import TYPE_CHECKING

import pytest

from server.kernel.gate.policy import (
    R5_REASON,
    R6_REASON,
    R10_REASON,
    R11_PREFIX,
    R12_REASON,
    R12_TAINTED_REASON,
    R13_REASON,
    REASON_EN,
    PolicyContext,
    is_oc,
    judge,
    needs_grant,
    needs_silence,
    owner_actor,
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
from server.kernel.scope import EXTERNAL_LABEL, OWNER_LABEL, Actor
from tests.fakes.scope import scope_for

if TYPE_CHECKING:
    from server.kernel.gate.ports import Change, SilenceIntent
    from server.kernel.scope import Label

T = datetime(2026, 12, 3, 9, 0, tzinfo=UTC)
BUTLER = Actor("butler", "butler")
ARTISAN = Actor("artisan", "art_1")
FACTS = GateFacts(counterparty=(Counterparty("c:zhang", "老张"),),
                  content=("老张，我晚十分钟到",), channel="message")
GRANT = GrantMatch("grt_1", "老周约的会，工作时间不冲突就接", 3)
PLAN = SilencePlan(wait_until=T + timedelta(hours=24), remind_at=T + timedelta(hours=22))
CLEAN = (OWNER_LABEL,)
TAINTED = (OWNER_LABEL, EXTERNAL_LABEL)


def req2(effect: EffectClass = EffectClass.OUTWARD, *, actor: Actor | None = BUTLER,
         target: str | None = "c:zhang", labels: tuple[Label, ...] = CLEAN,
         origin: Origin = Origin.BUTLER_DRAFTED, change: Change = "create",
         facts: GateFacts | None = FACTS, evidence_ref: str | None = None,
         on_silence: SilenceIntent | None = None) -> GateRequest:
    """造一条第二版的闸门请求；缺省是管家拟的、对老张发一条消息。"""
    return GateRequest(scope=scope_for("own_a", actor), effect=effect, action="outbound.send",
                       target=target, input_labels=labels, origin=origin, summary="给老张发消息",
                       change=change, facts=facts, evidence_ref=evidence_ref,
                       on_silence=on_silence)


def v2(*, pending_unknown: bool = False, grant: GrantMatch | None = None,
       silence: SilencePlan | None = None, vouched: bool = False) -> PolicyContext:
    """第二版判定上下文。"""
    return PolicyContext(pending_unknown, grant=grant, silence=silence, table="v2",
                         vouched=vouched)


OWNER = None  # req2(actor=None) 即主人本人


def test_v1_rejects_grant_or_silence() -> None:
    """第一版表不收授权与久不回规划。"""
    with pytest.raises(ValueError):
        judge(req2(), PolicyContext(False, grant=GRANT))
    with pytest.raises(ValueError):
        judge(req2(), PolicyContext(False, silence=PLAN))


def test_v1_rejects_vouched() -> None:
    """第一版表不收验戳结论。"""
    with pytest.raises(ValueError):
        judge(req2(), PolicyContext(False, vouched=True))


def test_v1_reasons_unchanged() -> None:
    """第一版下对外与承诺仍是 R5、R6，理由逐字。"""
    out = judge(req2(actor=OWNER), PolicyContext(False))
    assert (out.rule, out.verdict, out.reason) == ("R5", "deny", R5_REASON)
    assert (out.basis, out.grant_id, out.wait_until) == (None, None, None)
    commit = judge(req2(EffectClass.COMMITMENT, actor=OWNER), PolicyContext(False))
    assert (commit.rule, commit.verdict, commit.reason) == ("R6", "deny", R6_REASON)


def test_unknown_table_raises() -> None:
    """不认识的表抛 ``ValueError``（第三版起 ``"v3"`` 是认得的表，这里换成 ``"v4"``）。"""
    with pytest.raises(ValueError):
        judge(req2(), PolicyContext(False, table="v4"))  # type: ignore[arg-type]


def test_r10_owner_actor_even_tainted() -> None:
    """主人本人亲口说的，染了外来也放行。"""
    out = judge(req2(actor=OWNER, labels=TAINTED, origin=Origin.OWNER_SAID), v2())
    assert (out.rule, out.verdict, out.reason, out.basis) == (
        "R10", "allow", R10_REASON, "owner_said")


def test_r10_butler_needs_evidence() -> None:
    """管家声称主人说的，要带主人那条消息的 id。"""
    out = judge(req2(origin=Origin.OWNER_SAID, evidence_ref="msg_1"), v2(vouched=True))
    assert (out.rule, out.basis) == ("R10", "owner_said")
    out = judge(req2(origin=Origin.OWNER_SAID, evidence_ref=None), v2(vouched=True))
    assert (out.rule, out.verdict) == ("R12", "confirm")
    out = judge(req2(origin=Origin.OWNER_SAID, evidence_ref=""), v2(vouched=True))
    assert out.rule == "R12"


def test_r10_butler_needs_vouched() -> None:
    """R10 不信调用方：非主人本人要戳验过，且只认管家。"""
    out = judge(req2(origin=Origin.OWNER_SAID, evidence_ref="msg_1"), v2())
    assert (out.rule, out.verdict, out.basis) == ("R12", "confirm", None)
    out = judge(req2(actor=ARTISAN, origin=Origin.OWNER_SAID, evidence_ref="msg_1"),
                v2(vouched=True))
    assert (out.rule, out.verdict, out.basis) == ("R12", "confirm", None)
    out = judge(req2(actor=OWNER, origin=Origin.OWNER_SAID), v2())
    assert out.rule == "R10"


def test_owner_actor_requires_same_owner() -> None:
    """执行者 kind 是 owner 但 id 不是这位主人，不算主人本人。"""
    other = req2(actor=Actor("owner", "own_b"), origin=Origin.OWNER_SAID)
    assert owner_actor(other) is False
    assert judge(other, v2(vouched=True)).rule == "R12"


def test_r10_butler_tainted_goes_r12() -> None:
    """管家这边染了外来的，永远 R12、不给等到几点。"""
    out = judge(req2(labels=TAINTED, origin=Origin.OWNER_SAID, evidence_ref="msg_1",
                     on_silence="do"),
                v2(vouched=True, grant=GRANT, silence=PLAN))
    assert (out.rule, out.verdict, out.reason) == ("R12", "confirm", R12_TAINTED_REASON)
    assert out.wait_until is None


def test_r11_grant() -> None:
    """没染外来、有授权：R11 放行，理由带授权摘要。"""
    out = judge(req2(), v2(grant=GRANT))
    assert (out.rule, out.verdict, out.basis, out.grant_id) == ("R11", "allow", "grant", "grt_1")
    assert out.reason == "按你给的长期授权：老周约的会，工作时间不冲突就接"


def test_r12_wait_until() -> None:
    """能等时 R12 带上久不回的期限。"""
    out = judge(req2(on_silence="do"), v2(silence=PLAN))
    assert (out.rule, out.verdict, out.reason) == ("R12", "confirm", R12_REASON)
    assert out.wait_until == T + timedelta(hours=24)
    assert out.basis is None


def test_r12_no_wait_until_when_answers_or_no_on_silence() -> None:
    """回应外来条目、没说好到时怎么办、没有事实的，都不给等到几点。"""
    answering = replace(FACTS, answers="evt_1")
    for request in (req2(facts=answering, on_silence="do"), req2(on_silence=None),
                    req2(facts=None, on_silence="do")):
        out = judge(request, v2(silence=PLAN))
        assert (out.rule, out.wait_until) == ("R12", None)


def test_r13_money_approval() -> None:
    """钱与审批直接拒，主人本人也一样。"""
    for effect in (EffectClass.MONEY, EffectClass.APPROVAL):
        out = judge(req2(effect, actor=OWNER, origin=Origin.OWNER_SAID), v2(grant=GRANT))
        assert (out.rule, out.verdict, out.reason) == ("R13", "deny", R13_REASON)


def test_r1_beats_grant() -> None:
    """染了外来又要改已有的：R1 先于授权。"""
    out = judge(req2(labels=TAINTED, change="modify"), v2(grant=GRANT))
    assert (out.rule, out.verdict) == ("R1", "deny")


def test_r2_beats_owner_said_and_grant() -> None:
    """只由外来内容引出的对外，主人本人、授权都放不过去。"""
    out = judge(req2(actor=OWNER, origin=Origin.EXTERNAL_DERIVED), v2(grant=GRANT))
    assert (out.rule, out.verdict) == ("R2", "deny")


def test_r4_self_still_first() -> None:
    """发给主人自己仍是 R4。"""
    out = judge(req2(target="self"), v2(grant=GRANT))
    assert (out.rule, out.verdict, out.basis) == ("R4", "allow", None)


def test_v2_shared_rules() -> None:
    """R3、R8、R9 两张表一样。"""
    assert judge(req2(EffectClass.OWNER_DOMAIN), v2()).rule == "R3"
    assert judge(req2(EffectClass.READ_EXTERNAL), v2()).rule == "R8"
    assert judge(req2(EffectClass.MODEL_CALL), v2()).rule == "R7"
    assert judge(req2(EffectClass.SEARCH), v2(pending_unknown=True)).rule == "R0"


def test_is_oc() -> None:
    """对外与承诺是 OC，钱不是。"""
    assert is_oc(req2()) and is_oc(req2(EffectClass.COMMITMENT))
    assert not is_oc(req2(EffectClass.MONEY))


def test_needs_grant_matrix() -> None:
    """只有会走到 R11 的才问授权。"""
    assert needs_grant(req2(EffectClass.MONEY), pending_unknown=False) is False
    assert needs_grant(req2(actor=OWNER, origin=Origin.OWNER_SAID), pending_unknown=False) is False
    assert needs_grant(req2(labels=TAINTED), pending_unknown=False) is False
    assert needs_grant(req2(), pending_unknown=False) is True
    assert needs_grant(req2(), pending_unknown=True) is False
    assert needs_grant(req2(target="self"), pending_unknown=False) is False


def test_needs_silence_matrix() -> None:
    """「能等」的五个条件逐个去掉都为假。"""
    base = req2(on_silence="skip")
    assert needs_silence(base, pending_unknown=False, grant=None) is True
    assert needs_silence(base, pending_unknown=False, grant=GRANT) is False
    assert needs_silence(replace(base, facts=replace(FACTS, answers="evt_1")),
                         pending_unknown=False, grant=None) is False
    assert needs_silence(replace(base, facts=None), pending_unknown=False, grant=None) is False
    assert needs_silence(replace(base, input_labels=TAINTED), pending_unknown=False,
                         grant=None) is False
    assert needs_silence(replace(base, on_silence=None), pending_unknown=False,
                         grant=None) is False
    assert needs_silence(replace(base, origin=Origin.EXTERNAL_DERIVED), pending_unknown=False,
                         grant=None) is False


def test_reason_en_covers_v2() -> None:
    """英文表只收第二版五句。"""
    assert set(REASON_EN) == {R10_REASON, R11_PREFIX, R12_REASON, R12_TAINTED_REASON, R13_REASON}


CARRIED = replace(FACTS, carried_labels=(EXTERNAL_LABEL,))


def test_carried_labels_taint_grant() -> None:
    """``input_labels`` 干净而拟稿自带外来标签：授权放不过去，R12 且不给等到几点。"""
    out = judge(req2(facts=CARRIED, on_silence="do"), v2(grant=GRANT, silence=PLAN))
    assert (out.rule, out.verdict, out.reason) == ("R12", "confirm", R12_TAINTED_REASON)
    assert (out.basis, out.grant_id, out.wait_until) == (None, None, None)


def test_carried_labels_taint_owner_said() -> None:
    """拟稿自带外来标签时，验过戳的管家声称主人说的也走 R12。"""
    out = judge(req2(facts=CARRIED, origin=Origin.OWNER_SAID, evidence_ref="msg_1"),
                v2(vouched=True, grant=GRANT))
    assert (out.rule, out.verdict, out.reason) == ("R12", "confirm", R12_TAINTED_REASON)


def test_carried_labels_no_grant_or_silence() -> None:
    """拟稿自带外来标签时不问授权、不算能等。"""
    request = req2(facts=CARRIED, on_silence="do")
    assert needs_grant(request, pending_unknown=False) is False
    assert needs_silence(request, pending_unknown=False, grant=None) is False


def test_carried_labels_r1() -> None:
    """拟稿自带外来标签又要改已有的：R1。"""
    assert judge(req2(facts=CARRIED, change="modify"), v2()).rule == "R1"


def test_commitment_r10_r11_r12() -> None:
    """承诺与对外走同样的 R10、R11、R12。"""
    said = judge(req2(EffectClass.COMMITMENT, origin=Origin.OWNER_SAID, evidence_ref="msg_1"),
                 v2(vouched=True))
    assert (said.rule, said.verdict, said.basis) == ("R10", "allow", "owner_said")
    granted = judge(req2(EffectClass.COMMITMENT), v2(grant=GRANT))
    assert (granted.rule, granted.verdict, granted.basis, granted.grant_id) == (
        "R11", "allow", "grant", "grt_1")
    held = judge(req2(EffectClass.COMMITMENT, on_silence="do"), v2(silence=PLAN))
    assert (held.rule, held.verdict, held.reason) == ("R12", "confirm", R12_REASON)
    assert held.wait_until == PLAN.wait_until
