"""闸门事件的订阅（N1 稿第 5.2 节）：维护 ``pending`` / ``draft`` / ``discarded``，幂等。"""

from __future__ import annotations

from dataclasses import replace
from datetime import timedelta
from typing import Any

from server.kernel.events.envelope import EventEnvelope
from server.kernel.gate.ports import Origin
from server.kernel.scope import OWNER_LABEL, Actor
from tests.server.outbound.rig import BUTLER, OWNER, PLAN, Rig, T

OWN_WORDS_PLUS = "老张，我这边晚十分钟，九点十分到。"


def _event(type: str, payload: dict[str, Any], seq: int = 10_000) -> EventEnvelope:
    """造一条治理事件的信封（测重投与乱序）。"""
    return EventEnvelope(event_id=f"evt_{seq}", owner_id=OWNER.owner_id, seq=seq, type=type,
                         actor=Actor("system", "governance"), label=OWNER_LABEL, at=T,
                         commission_id=None, causation_id=None, payload=payload)


async def _pending(rig: Rig) -> tuple[str, str]:
    """一份在等主人定的稿。"""
    draft_id = await rig.draft(OWN_WORDS_PLUS)
    result = await rig.butler_send(draft_id)
    assert result.decision_id is not None
    return draft_id, result.decision_id


async def test_requested_is_idempotent() -> None:
    """``DecisionRequested`` 重投：状态已对就是空操作。"""
    rig = Rig(vouch=False)
    draft_id, decision_id = await _pending(rig)
    [requested] = await rig.envelopes("governance.DecisionRequested")
    before = await rig.stored_draft(draft_id)
    await rig.deliver(requested)
    after = await rig.stored_draft(draft_id)
    assert before == after and after.state == "pending"


async def test_silence_scheduled_records_intent() -> None:
    """``SilenceScheduled``：在等的稿记下到点时刻与打算（给「等我」与拟稿卡看）。"""
    rig = Rig(vouch=False)
    draft_id, decision_id = await _pending(rig)
    await rig.deliver(_event("governance.SilenceScheduled", {
        "decision_id": decision_id, "wait_until": PLAN.wait_until.isoformat(),
        "remind_at": None, "on_silence": "skip"}))
    d = await rig.stored_draft(draft_id)
    assert (d.on_silence, d.wait_until) == ("skip", PLAN.wait_until)
    view = await rig.bus.query(OWNER, "outbound.drafts", {"state": "pending"})
    assert view["drafts"][0]["on_silence"] == "skip"


async def test_settled_skip_back_to_draft() -> None:
    """久不回结论是不办：拟稿回到 draft，门后执行作废、什么都不发。"""
    rig = Rig(vouch=False)
    draft_id, decision_id = await _pending(rig)
    await rig.clock.advance(timedelta(hours=24).total_seconds())
    await rig.gate.settle(BUTLER, decision_id, act=False, reason="你一天没回，先不发")
    await rig.pump()
    d = await rig.stored_draft(draft_id)
    assert (d.state, d.decision_id, d.superseded) == ("draft", None, (decision_id,))
    assert rig.directory.message_sender.sent == []


async def test_late_request_after_back_ignored() -> None:
    """作废过的判定晚到的 ``DecisionRequested``：不把稿再拉回 pending。"""
    rig = Rig(vouch=False)
    draft_id, decision_id = await _pending(rig)
    [requested] = await rig.envelopes("governance.DecisionRequested")
    await rig.bus.dispatch(BUTLER, "outbound.edit_draft", {
        "draft_id": draft_id, "expected_version": 1, "body": "老张，晚点到。"},
        labels=[OWNER_LABEL], origin=Origin.BUTLER_DRAFTED)
    await rig.pump()
    await rig.deliver(replace(requested, event_id="evt_late", seq=9_999))
    assert (await rig.stored_draft(draft_id)).state == "draft"


async def test_approval_before_request_event_still_sends_once() -> None:
    """拍板事件先于本上下文处理 ``DecisionRequested``（处理器游标各走各的）：照样发一次。"""
    rig = Rig(vouch=False)
    draft_id = await rig.draft(OWN_WORDS_PLUS)
    result = await rig.bus.dispatch(BUTLER, "outbound.send_message",
                                    {"draft_id": draft_id, "draft_version": 1},
                                    labels=[OWNER_LABEL], origin=Origin.OWNER_SAID,
                                    evidence_ref="msg_1")
    assert result.waiting and result.decision_id is not None
    await rig.gate.resolve(OWNER, result.decision_id, approved=True)
    [made] = await rig.envelopes("governance.DecisionMade")
    await rig.runner.run_branch(made)  # 只投给门后执行；本上下文的订阅还没看到 DecisionRequested
    assert len(rig.directory.message_sender.sent) == 1
    await rig.pump()
    d = await rig.stored_draft(draft_id)
    assert d.state == "sent" and len(rig.directory.message_sender.sent) == 1


async def test_unrelated_events_ignored() -> None:
    """别的事件、不带拟稿的判定、批准与久不回办：订阅什么都不做。"""
    rig = Rig()
    await rig.decisions.handle(_event("governance.DecisionRequested", {
        "decision_id": "dec_x", "kind": "confirm", "summary": "s"}))
    await rig.decisions.handle(_event("governance.DecisionMade", {
        "decision_id": "dec_x", "resolution": "approved"}))
    await rig.decisions.handle(_event("governance.SilenceSettled", {
        "decision_id": "dec_x", "act": True, "reason": "r", "deferral_ref": None}))
    await rig.decisions.handle(_event("governance.GateDecided", {"decision_id": "dec_x"}))
    assert await rig.bus.query(OWNER, "outbound.drafts", {}) == {"drafts": []}
