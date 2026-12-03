"""匠人回报：成果卡与收口、重投只出一张卡、卡住的回报三项不齐不发。

覆盖验收 6（中段与后半）与 Review Focus 4（重投）。
"""

from __future__ import annotations

import json

from server.contexts.steward.commission.api import CommissionStep
from server.contexts.steward.domain.messages import ConcernCard, ResultCard
from server.kernel.models.ports import ModelNotConfigured, UsagePurpose
from server.kernel.scope import OwnerId
from tests.fakes.models import reply
from tests.server.steward.turn_rig import A, Rig, emit, events, rig


def _listen(r: Rig) -> None:
    """把三个工坊事件接到匠人回报上。"""
    r.w.events.on("workshop.JobAccepted", r.reports.on_job_accepted, name="steward.commissions")
    r.w.events.on("workshop.JobBlocked", r.reports.on_job_blocked, name="steward.commissions")
    r.w.events.on("workshop.JobFailed", r.reports.on_job_failed, name="steward.commissions")


async def _dispatched(r: Rig, brief: str) -> str:
    """开一件委托并派出去，交回委托 id。"""
    c = await r.w.commission.open(A, brief, source_message_id="msg_0")
    await r.w.commission.advance(A, c.id, CommissionStep("dispatched", "派了", ref="job_1"))
    return c.id


async def _cards(r: Rig, kind: type) -> list[object]:
    """对话里某种卡片。"""
    return [card for m in await r.docs.recent(A, limit=50) for card in m.cards
            if isinstance(card, kind)]


async def test_job_accepted_result_card() -> None:
    """验收 6 中段：成果交回 → 委托先 accepted 再收口，对话里一张成果卡，通知不算主动。"""
    r = rig()
    _listen(r)
    cid = await _dispatched(r, "做一份竞品对比表")
    await emit(r, A, "workshop.JobAccepted",
               {"job_id": "job_1", "artifact_ids": ["art_1"], "checks_passed": ["sections"]},
               commission_id=cid)
    c = await r.w.commission.get(A, cid)
    assert c is not None and c.state == "closed" and c.outcome == "办成了"
    assert c.last_step is not None and c.last_step.kind == "accepted"
    cards = await _cards(r, ResultCard)
    assert cards == [ResultCard("做一份竞品对比表", ("art_1",))]
    assert [(n.kind, n.proactive, n.ref) for _, n, _ in r.w.notifier.sent] == [
        ("result", False, cid)]
    sent = await events(r, "steward.ReplySent")
    assert [(e.actor.kind, e.payload["card_kinds"], e.payload["proactive"]) for e in sent] == [
        ("butler", ["result"], False)]


async def test_job_accepted_redelivered_once() -> None:
    """重投：同一事件再分发，或同一委托再来一条 JobAccepted，仍只有一张成果卡。"""
    r = rig()
    _listen(r)
    cid = await _dispatched(r, "做一份竞品对比表")
    payload = {"job_id": "job_1", "artifact_ids": ["art_1"], "checks_passed": ["sections"]}
    await emit(r, A, "workshop.JobAccepted", payload, commission_id=cid)
    r.w.events.redeliver(OwnerId("own_a"))
    await r.w.events.idle()
    await emit(r, A, "workshop.JobAccepted", payload, commission_id=cid)
    assert len(await _cards(r, ResultCard)) == 1
    assert len(r.w.notifier.sent) == 1


async def test_job_without_commission_skipped() -> None:
    """信封上没有委托 id：跳过，不发消息。"""
    r = rig()
    _listen(r)
    await emit(r, A, "workshop.JobAccepted",
               {"job_id": "job_1", "artifact_ids": [], "checks_passed": ["sections"]})
    assert await r.docs.recent(A, limit=5) == []


async def test_blocked_report_requires_three_parts() -> None:
    """验收 6 后半：缺备选的回报不发、委托不 blocked；三项齐全才出关注卡。"""
    r = rig()
    _listen(r)
    first = await _dispatched(r, "订下周去上海的机票")
    r.w.model.script = [reply(json.dumps({"reason": "缺出行日期",
                                          "needs_from_owner": "哪天走"}, ensure_ascii=False))]
    await emit(r, A, "workshop.JobBlocked",
               {"job_id": "job_1", "reason_code": "needs_input", "needs": ""},
               commission_id=first)
    c = await r.w.commission.get(A, first)
    assert c is not None and c.state == "dispatched"
    assert await r.docs.recent(A, limit=5) == []
    assert r.w.notifier.sent == []
    raised = await events(r, "steward.ConcernRaised")
    assert [(e.payload["kind"], e.payload["surfaced"]) for e in raised] == [("stall", False)]

    second = await _dispatched(r, "订酒店")
    r.w.model.script = [reply(json.dumps({"reason": "酒店系统报了个没见过的错",
                                          "alternatives": ["换一家酒店", "改用电话订"],
                                          "needs_from_owner": "预算上限"},
                                         ensure_ascii=False))]
    await emit(r, A, "workshop.JobBlocked",
               {"job_id": "job_2", "reason_code": "weird_code", "needs": "预算上限"},
               commission_id=second)
    c = await r.w.commission.get(A, second)
    assert c is not None and c.state == "blocked"
    cards = await _cards(r, ConcernCard)
    assert len(cards) == 1 and cards[0].options == ("换一家酒店", "改用电话订")  # type: ignore[attr-defined]
    call = r.w.model.calls[-1]
    assert call.purpose is UsagePurpose.OWNER_TASK and call.commission_id == second
    assert any(label.trust == "external" for label in call.request.input_labels)
    assert [(n.kind, n.proactive) for _, n, _ in r.w.notifier.sent] == [("result", False)]


async def test_failed_model_error_sends_nothing() -> None:
    """失败回报：原因认得、备选给了，只缺要补的信息时问模型；模型出错就不发、委托不动。"""
    r = rig()
    _listen(r)
    cid = await _dispatched(r, "整理发票")
    r.w.model.script = [ModelNotConfigured("没配")]
    await emit(r, A, "workshop.JobFailed",
               {"job_id": "job_1", "reason_code": "timeout", "alternatives": ["拆成两次做"]},
               commission_id=cid)
    c = await r.w.commission.get(A, cid)
    assert c is not None and c.state == "dispatched"
    assert r.w.notifier.sent == []
