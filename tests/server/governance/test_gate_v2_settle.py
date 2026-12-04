"""真闸门的久不回结论与收回（W3-0 契约稿第 3.5 节）：``settle``、``withdraw``、第二版 ``resolve``。

内存存储、可拨的假时钟（从 ``T`` 起）、``FakeSilence`` 给 ``wait_until = T+24h``；
缺省的一件是管家拟的对外消息、``on_silence="do"``、暂存号 ``dfr_1``。
"""

from __future__ import annotations

from dataclasses import replace
from datetime import UTC, datetime, timedelta
from typing import Any

import pytest

from server.contexts.governance import events as _events  # noqa: F401 —— 登记事件类型
from server.contexts.governance.adapters.documents import RECORDS, GovernanceDocuments
from server.contexts.governance.application.gate_service import GovernedGate
from server.contexts.governance.domain.models import Decision
from server.kernel.errors import PermissionDeniedError
from server.kernel.gate.policy import R0_REASON, PolicyContext, Verdict
from server.kernel.gate.ports import (
    Counterparty,
    DecisionNotWaiting,
    EffectClass,
    GateFacts,
    GateRequest,
    Origin,
    SilenceNotDue,
    SilencePlan,
)
from server.kernel.gate.seal import SealKey
from server.kernel.scope import OWNER_LABEL, Actor
from server.kernel.storage.memory import MemoryStorage
from tests.fakes.gate import FakeSilence
from tests.fakes.models import FakeBudget
from tests.fakes.scheduler import FakeClock
from tests.fakes.scope import scope_for

T = datetime(2026, 12, 3, 9, 0, tzinfo=UTC)
PLAN = SilencePlan(wait_until=T + timedelta(hours=24), remind_at=T + timedelta(hours=22))
FACTS = GateFacts(counterparty=(Counterparty("c:zhou", "老周"),), content=("周五可以",),
                  channel="message")
BUTLER_SCOPE = scope_for("own_a", Actor("butler", "butler"))
OWNER = scope_for("own_a")
REASON = "你一天没回，按说好的发了"


class Rig:
    """一个开第二版表的真闸门、它的内存存储与可拨的时钟。"""

    def __init__(self, *, table: Any = "v2", policy: Any = None) -> None:
        """造齐；``table="v1"`` 时不注入钥匙与久不回。"""
        self.clock = FakeClock(T)
        now = lambda: self.clock.now  # noqa: E731
        self.storage = MemoryStorage(clock=now)
        extra: dict[str, Any] = {} if policy is None else {"policy": policy}
        if table == "v2":
            extra |= {"silence": lambda: FakeSilence(PLAN), "seal_key": SealKey()}
        self.gate = GovernedGate(storage=lambda: self.storage, budget=FakeBudget, clock=now,
                                 table=table, **extra)

    async def waiting(self, **kw: Any) -> str:
        """造一件 ``wait_until = T+24h`` 的 confirm，交回判定号。"""
        request = GateRequest(
            scope=BUTLER_SCOPE, effect=EffectClass.OUTWARD, action="test.act",
            target="c:zhou", input_labels=(OWNER_LABEL,), origin=Origin.BUTLER_DRAFTED,
            summary="测试动作", change="create", facts=FACTS, on_silence="do",
            deferral_ref="dfr_1", **kw)
        decision = await self.gate.decide(request)
        assert (decision.verdict, decision.wait_until) == ("confirm", T + timedelta(hours=24))
        return decision.decision_id

    async def at(self, delta: timedelta) -> None:
        """把时钟往前拨到 ``T + delta``。"""
        await self.clock.advance((T + delta - self.clock.now).total_seconds())

    async def doc(self, decision_id: str) -> Decision:
        """读判定文档。"""
        found = await GovernanceDocuments().decision(self.storage.documents, OWNER, decision_id)
        assert found is not None
        return found[0]

    async def payloads(self, type: str) -> list[dict[str, Any]]:
        """读主人 A 某一类事件的载荷。"""
        return [e.payload for e in await self.storage.read(OWNER, types={type})]

    async def rows(self) -> list[dict[str, Any]]:
        """读全部留痕行（按写入先后）。"""
        page = await self.storage.documents.query(OWNER, RECORDS)
        return sorted((dict(i.body) for i in page.items), key=lambda r: r["sort_key"])


async def test_settle_before_wait_until_raises() -> None:
    """没到 ``wait_until``：抛 ``SilenceNotDue``，判定仍在等。"""
    rig = Rig()
    decision_id = await rig.waiting()
    await rig.at(timedelta(hours=23, minutes=59))
    with pytest.raises(SilenceNotDue):
        await rig.gate.settle(BUTLER_SCOPE, decision_id, act=True, reason=REASON)
    assert (await rig.doc(decision_id)).is_waiting


async def test_settle_at_wait_until_ok() -> None:
    """到点按说好的办：结论、依据、理由落文档；``SilenceSettled`` 一条；留痕一行；之后可记结果。"""
    rig = Rig()
    decision_id = await rig.waiting()
    await rig.at(timedelta(hours=24))
    await rig.gate.settle(BUTLER_SCOPE, decision_id, act=True, reason=REASON)
    doc = await rig.doc(decision_id)
    assert (doc.resolution, doc.basis, doc.settle_reason) == ("silence_act", "silence_rule",
                                                              REASON)
    assert doc.resolved_at == T + timedelta(hours=24)
    assert await rig.payloads("governance.SilenceSettled") == [
        {"decision_id": decision_id, "act": True, "reason": REASON, "deferral_ref": "dfr_1"}]
    last = (await rig.rows())[-1]
    assert (last["kind"], last["basis"], last["actor"]) == (
        "settled", "silence_rule", {"kind": "butler", "id": "butler"})
    await rig.gate.record(BUTLER_SCOPE, decision_id, outcome="done", receipt_ref="r-1")
    assert (await rig.doc(decision_id)).outcome == "done"


async def test_settle_skip_keeps_basis_empty() -> None:
    """到点先不办：结论 ``silence_skip``、不记依据，之后不能记结果。"""
    rig = Rig()
    decision_id = await rig.waiting()
    await rig.at(timedelta(hours=25))
    await rig.gate.settle(BUTLER_SCOPE, decision_id, act=False, reason="对方已经改期，先不发")
    doc = await rig.doc(decision_id)
    assert (doc.resolution, doc.basis) == ("silence_skip", None)
    with pytest.raises(ValueError, match="没放行"):
        await rig.gate.record(BUTLER_SCOPE, decision_id, outcome="done", receipt_ref=None)


async def test_settle_by_owner_denied() -> None:
    """主人本人不走 ``settle``（主人拍板走 ``resolve``）。"""
    rig = Rig()
    decision_id = await rig.waiting()
    await rig.at(timedelta(hours=24))
    with pytest.raises(PermissionDeniedError):
        await rig.gate.settle(OWNER, decision_id, act=True, reason=REASON)


async def test_settle_twice_same_noop_opposite_conflict() -> None:
    """同样的结论再调是空操作（不再发事件）；相反的结论抛 ``DecisionNotWaiting``。"""
    rig = Rig()
    decision_id = await rig.waiting()
    await rig.at(timedelta(hours=24))
    await rig.gate.settle(BUTLER_SCOPE, decision_id, act=True, reason=REASON)
    before = len(await rig.storage.read(OWNER))
    await rig.gate.settle(BUTLER_SCOPE, decision_id, act=True, reason=REASON)
    assert len(await rig.storage.read(OWNER)) == before
    with pytest.raises(DecisionNotWaiting):
        await rig.gate.settle(BUTLER_SCOPE, decision_id, act=False, reason=REASON)


async def _put_waiting(rig: Rig, decision_id: str, **changes: Any) -> None:
    """直接写一份在等、``wait_until = T+1h`` 的 confirm 判定文档（``decide`` 不会给这几种）。"""
    base = Decision(
        id=decision_id, effect="outward", action="test.act", target="c:zhou",
        origin=Origin.BUTLER_DRAFTED, tainted=False, summary="测试动作", verdict="confirm",
        rule="R12", reason="要先给你看过再办", waiting="confirm",
        wait_until=T + timedelta(hours=1), on_silence="do", created_at=T)
    async with rig.storage.unit_of_work(OWNER) as uow:
        await GovernanceDocuments().put_decision(uow, OWNER, replace(base, **changes),
                                                 expected_version=None)


@pytest.mark.parametrize("changes", [
    {"tainted": True},
    {"answers": "evt_1"},
    {"origin": Origin.EXTERNAL_DERIVED},
    {"effect": "money"},
    {"wait_until": None},
])
async def test_settle_refuses_tainted_answers_external(changes: dict[str, Any]) -> None:
    """染了外来、回复别人的来函、外来引出、不是 OC、没有 ``wait_until``：都 ``SilenceNotDue``。"""
    rig = Rig()
    await _put_waiting(rig, "dec_x", **changes)
    await rig.at(timedelta(hours=2))
    with pytest.raises(SilenceNotDue):
        await rig.gate.settle(BUTLER_SCOPE, "dec_x", act=True, reason=REASON)
    assert (await rig.doc("dec_x")).is_waiting


@pytest.mark.parametrize("reason", ["", "长" * 201, "sk-abcdefghijklmnopqrstuvwx"],
                         ids=["empty", "too_long", "credential"])
async def test_settle_reason_rules(reason: str) -> None:
    """理由空、超 200 字、形似凭据：``ValueError``，不截断，判定不动。"""
    rig = Rig()
    decision_id = await rig.waiting()
    await rig.at(timedelta(hours=24))
    with pytest.raises(ValueError):
        await rig.gate.settle(BUTLER_SCOPE, decision_id, act=True, reason=reason)
    assert (await rig.doc(decision_id)).is_waiting


async def test_settle_not_confirm() -> None:
    """R3 放行的判定没有在等：``DecisionNotWaiting``。"""
    rig = Rig()
    allowed = await rig.gate.decide(GateRequest(
        scope=BUTLER_SCOPE, effect=EffectClass.OWNER_DOMAIN, action="notes.add", target=None,
        input_labels=(OWNER_LABEL,), origin=Origin.BUTLER_DRAFTED, summary="记一笔",
        change="create"))
    assert allowed.verdict == "allow"
    with pytest.raises(DecisionNotWaiting):
        await rig.gate.settle(BUTLER_SCOPE, allowed.decision_id, act=True, reason=REASON)


async def test_settle_after_unknown_outcome_not_waiting() -> None:
    """按久不回办了、结果不明（转去等主人看）：不能再 ``settle`` 一次把它重办。"""
    rig = Rig()
    decision_id = await rig.waiting()
    await rig.at(timedelta(hours=24))
    await rig.gate.settle(BUTLER_SCOPE, decision_id, act=True, reason=REASON)
    await rig.gate.record(BUTLER_SCOPE, decision_id, outcome="unknown", receipt_ref=None)
    with pytest.raises(DecisionNotWaiting):
        await rig.gate.settle(BUTLER_SCOPE, decision_id, act=True, reason=REASON)


async def test_withdraw_only_waiting() -> None:
    """收回还在等的事：结论 ``withdrawn``、事件一条、留痕一行；再收回或主人本人收回都不行。"""
    rig = Rig()
    decision_id = await rig.waiting()
    with pytest.raises(PermissionDeniedError):
        await rig.gate.withdraw(OWNER, decision_id, reason="拟稿删了")
    await rig.gate.withdraw(BUTLER_SCOPE, decision_id, reason="拟稿删了")
    doc = await rig.doc(decision_id)
    assert (doc.resolution, doc.basis, doc.is_waiting) == ("withdrawn", None, False)
    assert await rig.payloads("governance.DecisionWithdrawn") == [
        {"decision_id": decision_id, "reason": "拟稿删了", "deferral_ref": "dfr_1"}]
    assert (await rig.rows())[-1]["kind"] == "withdrawn"
    with pytest.raises(DecisionNotWaiting):
        await rig.gate.withdraw(BUTLER_SCOPE, decision_id, reason="拟稿删了")
    with pytest.raises(ValueError):
        await rig.gate.withdraw(BUTLER_SCOPE, await rig.waiting(), reason="")


async def test_resolve_approved_sets_basis_owner_said() -> None:
    """第二版批准：依据记 ``owner_said``，``DecisionMade`` 带暂存号与动作；之后不能再 ``settle``。"""
    rig = Rig()
    decision_id = await rig.waiting()
    await rig.gate.resolve(OWNER, decision_id, approved=True)
    assert (await rig.doc(decision_id)).basis == "owner_said"
    assert await rig.payloads("governance.DecisionMade") == [
        {"decision_id": decision_id, "resolution": "approved", "deferral_ref": "dfr_1",
         "action": "test.act"}]
    assert (await rig.rows())[-1]["basis"] == "owner_said"
    await rig.at(timedelta(hours=24))
    with pytest.raises(DecisionNotWaiting):
        await rig.gate.settle(BUTLER_SCOPE, decision_id, act=True, reason=REASON)


async def test_resolve_rejected_v2_payload_has_v2_keys() -> None:
    """第二版驳回：依据不动，``DecisionMade`` 照样带暂存号与动作（门后执行据此作废暂存）。"""
    rig = Rig()
    decision_id = await rig.waiting()
    await rig.gate.resolve(OWNER, decision_id, approved=False)
    assert (await rig.doc(decision_id)).basis is None
    assert await rig.payloads("governance.DecisionMade") == [
        {"decision_id": decision_id, "resolution": "rejected", "deferral_ref": "dfr_1",
         "action": "test.act"}]


def _confirm(request: GateRequest, ctx: PolicyContext) -> Verdict:
    """测试用策略：一律要主人定（同 L6 的测法）。"""
    return Verdict("R9", "confirm", "要主人定")


async def test_v1_resolve_payload_unchanged() -> None:
    """第一版表批准：``DecisionMade`` 载荷键与合并前相同，不记依据。"""
    rig = Rig(table="v1", policy=_confirm)
    decision = await rig.gate.decide(GateRequest(
        scope=OWNER, effect=EffectClass.OUTWARD, action="mail.send", target="c:zhou",
        input_labels=(OWNER_LABEL,), origin=Origin.OWNER_SAID, summary="发信",
        change="create"))
    await rig.gate.request_confirmation(OWNER, decision.decision_id)
    await rig.gate.resolve(OWNER, decision.decision_id, approved=True)
    (made,) = await rig.payloads("governance.DecisionMade")
    assert set(made) == {"decision_id", "resolution"}
    assert (await rig.doc(decision.decision_id)).basis is None


async def test_eval_gates_settle_and_withdraw() -> None:
    """评测替身：``AllowAllGate`` 从不 confirm（认识的判定号 ``DecisionNotWaiting``，不认识的
    ``DecisionNotFound``）；``LateGate`` 把 ``settle``、``withdraw`` 照转给组合出来的闸门。"""
    from evals.adapters._allow_all import AllowAllGate
    from evals.adapters._pinned import LateGate
    from server.kernel.gate.ports import DecisionNotFound

    allow = AllowAllGate()
    allowed = await allow.decide(GateRequest(
        scope=BUTLER_SCOPE, effect=EffectClass.OUTWARD, action="test.act", target="c:zhou",
        input_labels=(OWNER_LABEL,), origin=Origin.BUTLER_DRAFTED, summary="测试动作",
        change="create"))
    with pytest.raises(DecisionNotWaiting):
        await allow.settle(BUTLER_SCOPE, allowed.decision_id, act=True, reason=REASON)
    with pytest.raises(DecisionNotWaiting):
        await allow.withdraw(BUTLER_SCOPE, allowed.decision_id, reason="拟稿删了")
    with pytest.raises(DecisionNotFound):
        await allow.settle(BUTLER_SCOPE, "dec_missing", act=True, reason=REASON)
    rig = Rig()
    late = LateGate(lambda: rig.gate)
    settled, withdrawn = await rig.waiting(), await rig.waiting()
    await rig.at(timedelta(hours=24))
    await late.settle(BUTLER_SCOPE, settled, act=True, reason=REASON)
    await late.withdraw(BUTLER_SCOPE, withdrawn, reason="拟稿删了")
    assert ((await rig.doc(settled)).resolution, (await rig.doc(withdrawn)).resolution) == (
        "silence_act", "withdrawn")


async def test_v1_withdraw_unknown_outcome_keeps_r0() -> None:
    """第一版表同样：放行后结果不明那一轮不能被收回，同一幂等键再判仍是 R0 拒绝。"""
    rig = Rig(table="v1")
    request = GateRequest(
        scope=BUTLER_SCOPE, effect=EffectClass.OWNER_DOMAIN, action="notes.add", target=None,
        input_labels=(OWNER_LABEL,), origin=Origin.BUTLER_DRAFTED, summary="记一笔",
        change="create", idempotency_key="k1")
    first = await rig.gate.decide(request)
    await rig.gate.record(BUTLER_SCOPE, first.decision_id, outcome="unknown", receipt_ref=None)
    with pytest.raises(DecisionNotWaiting):
        await rig.gate.withdraw(BUTLER_SCOPE, first.decision_id, reason="拟稿删了")
    again = await rig.gate.decide(request)
    assert (again.verdict, again.reason) == ("deny", R0_REASON)
    assert (await rig.doc(first.decision_id)).is_waiting
