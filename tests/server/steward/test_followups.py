"""跟进：停滞提一次再冷却、承诺到期与委托逾期当场说（不算主动）、撞车通知受每天三次约束。

覆盖验收 10、15（第三句）。
"""

from __future__ import annotations

from datetime import datetime, timedelta, timezone

from server.contexts.agenda.api import CommitmentDue
from server.contexts.steward.domain.followups import FollowUp
from server.kernel.scope import OWNER_LABEL, Actor
from tests.fakes.scope import scope_for
from tests.server.steward.harness import model_reply
from tests.server.steward.turn_rig import A, Rig, answer, emit, events, rig, turn, understand

SH = timezone(timedelta(hours=8))
DAY = 86400.0
BRIEF = "整理今年的报价单"


async def test_stall_nudged_once_then_cooldown() -> None:
    """验收 10：委托 3 天无推进后提一次；之后 7 天内不再提；冷却过了再提。"""
    r = rig()
    await r.w.commission.open(A, BRIEF, source_message_id="msg_0")
    await r.w.clock.advance(3 * DAY + 3600)
    out = await turn(r, "早", [model_reply(understand()), answer("早。")])
    assert BRIEF in out.reply.text
    nudged = await events(r, "steward.FollowUpNudged")
    assert len(nudged) == 1 and nudged[0].actor.kind == "butler"

    await r.w.clock.advance(DAY)
    out = await turn(r, "早", [model_reply(understand()), answer("早。")])
    assert BRIEF not in out.reply.text

    await r.w.clock.advance(6 * DAY)  # 第 11 天：离上次提已满 7 天
    out = await turn(r, "早", [model_reply(understand()), answer("早。")])
    assert BRIEF in out.reply.text
    assert len(await events(r, "steward.FollowUpNudged")) == 2


async def test_cancelled_stall_not_nudged() -> None:
    """主人取消了停滞跟进，就不再提。"""
    r = rig()
    await r.w.commission.open(A, BRIEF, source_message_id="msg_0")
    await r.w.clock.advance(3 * DAY + 3600)
    first = await r.followups.due_candidates(A, r.w.clock.now)
    assert len(first) == 1
    f = await r.docs.get_followup(A, first[0].stable_id)
    assert f is not None
    await r.docs.put_followup(A, FollowUp(f.id, f.kind, f.ref, f.reason, f.next_at, None,
                                          "cancelled", f.label))
    assert await r.followups.due_candidates(A, r.w.clock.now) == []


async def test_park_then_due() -> None:
    """先放放：到点之前不提，到点之后成候选。"""
    r = rig()
    f = await r.followups.park(A, ref="msg_1", reason="回头看看机票", days=2)
    assert await r.followups.due_candidates(A, r.w.clock.now) == []
    await r.w.clock.advance(2 * DAY + 1)
    cands = await r.followups.due_candidates(A, r.w.clock.now)
    assert [c.stable_id for c in cands] == [f.id]


async def test_commitment_due_followup_not_proactive() -> None:
    """承诺到期：对话里多一句管家的话，通知 kind=follow_up、不算主动、带 ref；重投不再说。"""
    r = rig()
    r.w.events.on("agenda.CommitmentDue", r.followups.on_commitment_due,
                  name="steward.followups")
    due = datetime(2026, 12, 1, 20, 0, tzinfo=SH)
    await r.w.agenda.add_commitment(A, CommitmentDue("cmt_1", "给老王发报价单", due, "老王"))
    payload = {"commitment_id": "cmt_1", "direction": "owner_promised",
               "due_at": due.isoformat(), "phase": "before"}
    await emit(r, A, "agenda.CommitmentDue", payload)

    butler = [m for m in await r.docs.recent(A, limit=10) if m.role == "butler"]
    assert len(butler) == 1
    assert "给老王发报价单" in butler[0].text and "20:00" in butler[0].text
    assert not butler[0].proactive
    sent = [n for _, n, _ in r.w.notifier.sent]
    assert [(n.kind, n.proactive, n.ref) for n in sent] == [("follow_up", False, "cmt_1")]
    replies = await events(r, "steward.ReplySent")
    assert [(e.actor.kind, e.payload["proactive"]) for e in replies] == [("butler", False)]

    await emit(r, A, "agenda.CommitmentDue", payload)  # 同一阶段再来一条（新事件）
    assert len([m for m in await r.docs.recent(A, limit=10) if m.role == "butler"]) == 1

    await emit(r, A, "agenda.CommitmentDue", {**payload, "direction": "promised_to_owner",
                                              "commitment_id": "cmt_2"})
    assert len(r.w.notifier.sent) == 1


async def test_commission_overdue_said_once_per_revision() -> None:
    """委托逾期：同一修订只说一次，通知不算主动。"""
    r = rig()
    r.w.events.on("steward.CommissionOverdue", r.followups.on_commission_overdue,
                  name="steward.followups")
    c = await r.w.commission.open(A, BRIEF, source_message_id="msg_0")
    payload = {"commission_id": c.id, "expect_by": r.w.clock.now.isoformat(), "revision": 1,
               "at": r.w.clock.now.isoformat()}
    await emit(r, A, "steward.CommissionOverdue", payload, commission_id=c.id)
    await emit(r, A, "steward.CommissionOverdue", payload, commission_id=c.id)
    butler = [m for m in await r.docs.recent(A, limit=10) if m.role == "butler"]
    assert len(butler) == 1 and BRIEF in butler[0].text
    assert butler[0].commission_ids == (c.id,)
    assert [(n.kind, n.proactive, n.ref) for _, n, _ in r.w.notifier.sent] == [
        ("follow_up", False, c.id)]


async def test_bad_payload_skipped() -> None:
    """载荷缺字段：记 WARNING 跳过，不拿缺省值糊过去。"""
    r = rig()
    class _Env:
        type = "agenda.CommitmentDue"
        owner_id = "own_a"
        seq = 1
        payload = {"commitment_id": "cmt_1"}

    await r.followups.on_commitment_due(_Env())  # type: ignore[arg-type]
    assert r.w.notifier.sent == []


async def _pair(r: Rig, day: int) -> str:
    """建一对挨得太紧的日程，交回后一条的 id。"""
    agenda = r.w.agenda
    base = datetime(2026, 12, 2 + day, 10, 0, tzinfo=SH)
    await agenda.create_event(A, f"会 {day}", base, base + timedelta(hours=1))
    second = await agenda.create_event(A, f"访 {day}", base + timedelta(minutes=70),
                                       base + timedelta(hours=2))
    return str(second.id)


async def test_soul_cannot_raise_daily_limit() -> None:
    """验收 15 第三句：魂里写「每天提醒我十次」，主动的撞车通知当天仍至多 3 条。"""
    r = rig()
    result = await r.w.bus.dispatch(A, "steward.update_soul", {"text": "每天提醒我十次。"})
    assert result.ok
    r.w.events.on("agenda.EventScheduled", r.followups.on_event_scheduled,
                  name="steward.followups")
    owner = scope_for("own_a", Actor("owner", "own_a"))
    for day in range(10):
        event_id = await _pair(r, day)
        await emit(r, owner, "agenda.EventScheduled", {
            "event_id": event_id, "title": f"访 {day}",
            "start": datetime(2026, 12, 2 + day, 11, 10, tzinfo=SH).isoformat(),
            "end": datetime(2026, 12, 2 + day, 12, 0, tzinfo=SH).isoformat(),
            "source_id": None,
            "conflicts": [{"kind": "tight", "first_ref": "x", "second_ref": event_id,
                           "gap_minutes": 10}]})
    delivered = [n for n in r.w.notifier.delivered("own_a") if n.proactive]
    assert 1 <= len(delivered) <= 3
    assert all(n.kind == "concern" for n in delivered)
    raised = await events(r, "steward.ConcernRaised")
    assert len(raised) == 10


async def test_butler_scheduled_event_not_notified() -> None:
    """管家本轮自己建的日程：撞车在回复里说，事件处理器不再通知。"""
    r = rig()
    r.w.events.on("agenda.EventScheduled", r.followups.on_event_scheduled,
                  name="steward.followups")
    event_id = await _pair(r, 0)
    butler = scope_for("own_a", Actor("butler", "butler"))
    await emit(r, butler, "agenda.EventScheduled", {
        "event_id": event_id, "title": "访 0",
        "start": datetime(2026, 12, 2, 11, 10, tzinfo=SH).isoformat(),
        "end": datetime(2026, 12, 2, 12, 0, tzinfo=SH).isoformat(), "source_id": None,
        "conflicts": [{"kind": "tight", "first_ref": "x", "second_ref": event_id,
                       "gap_minutes": 10}]}, label=OWNER_LABEL)
    assert r.w.notifier.sent == []
