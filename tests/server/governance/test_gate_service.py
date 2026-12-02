"""真闸门 ``GovernedGate`` 的服务测试：落库、事件、留痕、幂等与拍板只记不办。"""

from __future__ import annotations

from datetime import UTC, datetime
from typing import Any

import pytest

from server.contexts.governance import events as _events  # noqa: F401 —— 登记事件类型
from server.contexts.governance.adapters.documents import RECORDS, GovernanceDocuments
from server.contexts.governance.application.gate_service import GovernedGate
from server.kernel.errors import ConflictError, PermissionDeniedError
from server.kernel.gate.policy import PolicyContext, Verdict, judge
from server.kernel.gate.ports import DecisionNotFound, EffectClass, GateRequest
from server.kernel.models.ports import UsagePurpose
from server.kernel.scope import EXTERNAL_LABEL, Actor
from server.kernel.storage.memory import MemoryStorage
from tests.contracts.gate_suite import A, B, req
from tests.fakes.models import FakeBudget
from tests.fakes.scope import scope_for

T = datetime(2026, 11, 30, 8, 0, tzinfo=UTC)
DOCS = GovernanceDocuments()


def _make(policy: Any = None) -> tuple[GovernedGate, MemoryStorage, FakeBudget]:
    """造闸门、存储与假预算。"""
    storage, budget = MemoryStorage(), FakeBudget()
    kw: dict[str, Any] = {} if policy is None else {"policy": policy}
    gate = GovernedGate(storage=lambda: storage, budget=lambda: budget, clock=lambda: T, **kw)
    return gate, storage, budget


async def _events_of(storage: MemoryStorage, *types: str) -> list[Any]:
    """读 A 的某些类型的事件。"""
    return await storage.read(A, types=set(types))


def _always_confirm(request: GateRequest, ctx: PolicyContext) -> Verdict:
    """测试用策略：恒给 confirm。"""
    return Verdict("R9", "confirm", "要主人定")


async def test_decide_writes_decision_event_and_record() -> None:
    """一次 decide：一条判定、一条 GateDecided、一行留痕。"""
    gate, storage, _ = _make()
    d = await gate.decide(req(EffectClass.OWNER_DOMAIN))
    page = await storage.documents.query(A, "governance.decision")
    assert len(page.items) == 1
    body = page.items[0].body
    assert page.items[0].id == d.decision_id and d.decision_id.startswith("dec_")
    assert body["rule"] == "R3" and body["tainted"] is False and body["summary"] == "测试动作"
    evs = await _events_of(storage, "governance.GateDecided")
    assert len(evs) == 1 and evs[0].payload["decision_id"] == d.decision_id
    recs = await storage.documents.query(A, RECORDS)
    assert len(recs.items) == 1
    row = recs.items[0].body
    assert recs.items[0].id.startswith("rec_")
    assert (row["kind"], row["verdict"], row["ref"]) == ("decided", "allow", d.decision_id)


def _always_deny(request: GateRequest, ctx: PolicyContext) -> Verdict:
    """测试用策略：恒给 deny。"""
    return Verdict("R1", "deny", "不让做")


async def test_decided_event_and_record_carry_origin_change_and_target() -> None:
    """GateDecided 带 origin 与 change；留痕行带 effect、target、origin、decision_id；allow 不发 GateDenied。"""
    gate, storage, _ = _make()
    d = await gate.decide(req(EffectClass.OWNER_DOMAIN, target="self", change="modify"))
    ev = (await _events_of(storage, "governance.GateDecided"))[0]
    assert ev.payload["origin"] == "owner_said" and ev.payload["change"] == "modify"
    row = (await storage.documents.query(A, RECORDS)).items[0]
    assert row.body["target"] == "self" and row.body["origin"] == "owner_said"
    assert row.body["decision_id"] == d.decision_id
    assert await _events_of(storage, "governance.GateDenied") == []


async def test_deny_appends_gate_denied_in_same_unit() -> None:
    """判 deny 时同一事务追加 GateDenied，载荷含判定号、规则、理由、效应、动作、来源。"""
    gate, storage, _ = _make(_always_deny)
    d = await gate.decide(req(EffectClass.OWNER_DOMAIN))
    evs = await _events_of(storage, "governance.GateDenied")
    assert len(evs) == 1
    assert evs[0].payload == {
        "decision_id": d.decision_id, "rule": "R1", "reason": "不让做",
        "effect": str(EffectClass.OWNER_DOMAIN), "action": "test.act", "origin": "owner_said"}
    assert len(await _events_of(storage, "governance.GateDecided")) == 1


async def test_old_record_body_without_new_fields_still_reads() -> None:
    """旧留痕行（没有 target / origin / decision_id）仍可读，新字段是 None。"""
    from server.contexts.governance.domain.models import RecordItem

    gate, storage, _ = _make()
    await gate.decide(req(EffectClass.OWNER_DOMAIN))
    doc = (await storage.documents.query(A, RECORDS)).items[0]
    old = {k: v for k, v in doc.body.items() if k not in ("target", "origin", "decision_id")}
    item = RecordItem.from_body(doc.id, old)
    assert (item.target, item.origin, item.decision_id) == (None, None, None)


async def test_external_label_marks_tainted() -> None:
    """标签含外部：判定与事件的 tainted 为真。"""
    gate, storage, _ = _make()
    d = await gate.decide(req(EffectClass.OWNER_DOMAIN, labels=(EXTERNAL_LABEL,)))
    found = await DOCS.decision(storage.documents, A, d.decision_id)
    assert found is not None and found[0].tainted is True
    evs = await _events_of(storage, "governance.GateDecided")
    assert evs[0].payload["tainted"] is True


async def test_long_summary_rejected() -> None:
    """201 字摘要抛 ValueError，什么都没写。"""
    gate, storage, _ = _make()
    r = req(EffectClass.OWNER_DOMAIN)
    long = GateRequest(**{**r.__dict__, "summary": "字" * 201})
    with pytest.raises(ValueError, match="200"):
        await gate.decide(long)
    assert (await storage.documents.query(A, "governance.decision")).items == []
    assert (await storage.documents.query(A, RECORDS)).items == []
    assert await _events_of(storage, "governance.GateDecided") == []


async def test_unknown_outcome_goes_to_waiting() -> None:
    """结果不明：进等待，发 DecisionRequested；同 key 再判 R0 deny。"""
    gate, storage, _ = _make()
    d = await gate.decide(req(EffectClass.OWNER_DOMAIN, key="k"))
    await gate.record(A, d.decision_id, outcome="unknown", receipt_ref=None)
    assert [x.id for x in await DOCS.waiting(storage.documents, A)] == [d.decision_id]
    evs = await _events_of(storage, "governance.DecisionRequested")
    assert [e.payload["kind"] for e in evs] == ["unknown_outcome"]
    again = await gate.decide(req(EffectClass.OWNER_DOMAIN, key="k"))
    assert again.verdict == "deny" and "不清楚" in again.reason
    rows = (await storage.documents.query(A, RECORDS)).items
    assert sorted(r.body["kind"] for r in rows) == ["decided", "decided", "outcome"]


async def test_resolve_records_only() -> None:
    """拍板只记：事件只多一条 DecisionMade，不问预算、不办任何事；再判放行。"""
    gate, storage, budget = _make()
    d = await gate.decide(req(EffectClass.OWNER_DOMAIN, key="k"))
    await gate.record(A, d.decision_id, outcome="unknown", receipt_ref=None)
    before = len(await storage.read(A))
    asked = list(budget.asked)
    await gate.resolve(A, d.decision_id, approved=True)
    after = await storage.read(A)
    assert len(after) == before + 1 and after[-1].type == "governance.DecisionMade"
    assert budget.asked == asked
    assert (await gate.decide(req(EffectClass.OWNER_DOMAIN, key="k"))).verdict == "allow"


async def test_resolve_twice() -> None:
    """同结论两次无错只一条 DecisionMade；相反结论冲突；不在等待的冲突。"""
    gate, storage, _ = _make()
    d = await gate.decide(req(EffectClass.OWNER_DOMAIN, key="k"))
    with pytest.raises(ConflictError):
        await gate.resolve(A, d.decision_id, approved=True)
    await gate.record(A, d.decision_id, outcome="unknown", receipt_ref=None)
    await gate.resolve(A, d.decision_id, approved=True)
    await gate.resolve(A, d.decision_id, approved=True)
    assert len(await _events_of(storage, "governance.DecisionMade")) == 1
    with pytest.raises(ConflictError):
        await gate.resolve(A, d.decision_id, approved=False)
    with pytest.raises(DecisionNotFound):
        await gate.resolve(B, d.decision_id, approved=True)


async def test_record_twice() -> None:
    """同结果两次无错只一条 EffectRecorded；不同结果冲突；deny 的判定 ValueError。"""
    gate, storage, _ = _make()
    d = await gate.decide(req(EffectClass.OWNER_DOMAIN))
    await gate.record(A, d.decision_id, outcome="done", receipt_ref="r1")
    await gate.record(A, d.decision_id, outcome="done", receipt_ref="r1")
    assert len(await _events_of(storage, "governance.EffectRecorded")) == 1
    with pytest.raises(ConflictError):
        await gate.record(A, d.decision_id, outcome="failed", receipt_ref="r1")
    with pytest.raises(ConflictError):
        await gate.record(A, d.decision_id, outcome="done", receipt_ref="r2")
    denied = await gate.decide(req(EffectClass.MONEY))
    with pytest.raises(ValueError, match="没放行"):
        await gate.record(A, denied.decision_id, outcome="done", receipt_ref=None)


async def test_confirm_flow() -> None:
    """confirm：请求确认进等待；拍板前不能记结果；批准后能记。"""
    gate, storage, _ = _make(_always_confirm)
    d = await gate.decide(req(EffectClass.OWNER_DOMAIN))
    assert d.verdict == "confirm"
    await gate.request_confirmation(A, d.decision_id)
    assert [x.waiting for x in await DOCS.waiting(storage.documents, A)] == ["confirm"]
    evs = await _events_of(storage, "governance.DecisionRequested")
    assert [e.payload["kind"] for e in evs] == ["confirm"]
    with pytest.raises(ValueError, match="没放行"):
        await gate.record(A, d.decision_id, outcome="done", receipt_ref=None)
    await gate.resolve(A, d.decision_id, approved=True)
    await gate.record(A, d.decision_id, outcome="done", receipt_ref=None)
    found = await DOCS.decision(storage.documents, A, d.decision_id)
    assert found is not None and found[0].outcome == "done"


async def test_budget_not_asked_when_r1_hits() -> None:
    """R1 先拒：不问预算。"""
    gate, _, budget = _make()
    d = await gate.decide(req(EffectClass.MODEL_CALL, labels=(EXTERNAL_LABEL,), change="modify",
                              purpose=UsagePurpose.OWNER_TASK))
    assert d.verdict == "deny" and budget.asked == []


def _confirm_unless_pending(request: GateRequest, ctx: PolicyContext) -> Verdict:
    """测试用策略：结果不明走 R0，否则恒 confirm。"""
    return judge(request, ctx) if ctx.pending_unknown else _always_confirm(request, ctx)


async def test_unknown_after_approved_confirm_starts_new_waiting() -> None:
    """批准过的 confirm 记结果不明：重新进等待，同 key 被 R0 拦，再拍板解除。"""
    gate, storage, _ = _make(_confirm_unless_pending)
    d = await gate.decide(req(EffectClass.OWNER_DOMAIN, key="k"))
    await gate.request_confirmation(A, d.decision_id)
    await gate.resolve(A, d.decision_id, approved=True)
    await gate.record(A, d.decision_id, outcome="unknown", receipt_ref=None)
    assert [x.id for x in await DOCS.waiting(storage.documents, A)] == [d.decision_id]
    kinds = [e.payload["kind"] for e in await _events_of(storage, "governance.DecisionRequested")]
    assert kinds == ["confirm", "unknown_outcome"]
    assert len(await _events_of(storage, "governance.DecisionMade")) == 1
    again = await gate.decide(req(EffectClass.OWNER_DOMAIN, key="k"))
    assert again.verdict == "deny" and "不清楚" in again.reason
    await gate.resolve(A, d.decision_id, approved=True)
    assert await DOCS.waiting(storage.documents, A) == []
    assert not await DOCS.has_unknown(storage.documents, A, "k")


async def test_record_of_other_owners_decision_not_found() -> None:
    """别的主人记我的判定：DecisionNotFound。"""
    gate, _, _ = _make()
    d = await gate.decide(req(EffectClass.OWNER_DOMAIN))
    with pytest.raises(DecisionNotFound):
        await gate.record(B, d.decision_id, outcome="done", receipt_ref=None)


async def test_resolve_owner_only() -> None:
    """只有主人本人能拍板：管家的作用域被拒，什么都没写。"""
    gate, storage, _ = _make()
    d = await gate.decide(req(EffectClass.OWNER_DOMAIN, key="k"))
    await gate.record(A, d.decision_id, outcome="unknown", receipt_ref=None)
    before = len(await storage.read(A))
    with pytest.raises(PermissionDeniedError, match="只有主人本人"):
        await gate.resolve(scope_for("own_a", Actor("butler", "butler")), d.decision_id,
                           approved=True)
    assert len(await storage.read(A)) == before
    found = await DOCS.decision(storage.documents, A, d.decision_id)
    assert found is not None and found[0].resolution is None
