"""跟进与关注：标签一路带着、推后到点再提、提过就了结（终审修正 2、3）。"""

from __future__ import annotations

from datetime import datetime, timedelta, timezone
from typing import Any

from server.contexts.agenda.api import CommitmentDue
from server.contexts.steward.adapters.documents import ConcernRecord
from server.kernel.gate.ports import UndoRegistry
from server.kernel.scope import EXTERNAL_LABEL
from tests.server.steward.turn_rig import A, Rig, emit, rig

SH = timezone(timedelta(hours=8))
DAY = 86400.0
BRIEF = "整理今年的报价单"


def _commands(r: Rig) -> Any:
    """取撤回登记处（``rig`` 已把本线命令登记到总线）。"""
    return r.w.ports[UndoRegistry]


async def test_followup_label_kept_through_nudge_and_commands() -> None:
    """外来标签的跟进：候选随它，登记提过、推后、撤回、取消后存着的标签都不变成主人。"""
    r = rig()
    undo = _commands(r)
    f = await r.followups.park(A, ref="msg_1", reason="外来的事", days=1,
                               label=EXTERNAL_LABEL)
    await r.w.clock.advance(DAY + 1)
    [cand] = await r.followups.due_candidates(A, r.w.clock.now)
    assert cand.label == EXTERNAL_LABEL
    snoozed = await r.w.bus.dispatch(A, "steward.snooze_followup",
                                     {"followup_id": f.id, "days": 2})
    assert snoozed.ok and snoozed.undo is not None
    assert (await r.docs.get_followup(A, f.id)).label == EXTERNAL_LABEL  # type: ignore[union-attr]
    await undo.undo(A, snoozed.undo.undo_id)
    assert (await r.docs.get_followup(A, f.id)).label == EXTERNAL_LABEL  # type: ignore[union-attr]
    await r.followups.mark_nudged(A, [f.id], r.w.clock.now)
    assert (await r.docs.get_followup(A, f.id)).label == EXTERNAL_LABEL  # type: ignore[union-attr]


async def test_cancel_keeps_label() -> None:
    """取消一条外来标签的跟进，标签不变。"""
    r = rig()
    f = await r.followups.park(A, ref="msg_1", reason="外来的事", days=1,
                               label=EXTERNAL_LABEL)
    assert (await r.w.bus.dispatch(A, "steward.cancel_followup", {"followup_id": f.id})).ok
    got = await r.docs.get_followup(A, f.id)
    assert got is not None and got.state == "cancelled" and got.label == EXTERNAL_LABEL


async def test_dismiss_concern_keeps_label() -> None:
    """打发掉一条外来标签的关注，改写后标签不变。"""
    r = rig()
    await r.docs.put_concern(A, ConcernRecord("c1", "stall", None, None, "外来摘要", 0.5,
                                              False, False, None, 0, EXTERNAL_LABEL))
    assert (await r.w.bus.dispatch(A, "steward.dismiss_concern", {"concern_id": "c1"})).ok
    got = await r.docs.get_concern(A, "c1")
    assert got is not None and got.dismissed and got.label == EXTERNAL_LABEL


async def test_snoozed_parked_followup_comes_back() -> None:
    """推后不是取消：推后的跟进过了新的下次时间照样提。"""
    r = rig()
    f = await r.followups.park(A, ref="msg_1", reason="回头看看机票", days=1)
    await r.w.clock.advance(DAY + 1)
    assert (await r.w.bus.dispatch(A, "steward.snooze_followup",
                                   {"followup_id": f.id, "days": 3})).ok
    assert await r.followups.due_candidates(A, r.w.clock.now) == []
    await r.w.clock.advance(3 * DAY + 1)
    assert [c.stable_id for c in await r.followups.due_candidates(A, r.w.clock.now)] == [f.id]


async def test_snoozed_stall_comes_back() -> None:
    """停滞跟进推后几天，到点还停着就再提。"""
    r = rig()
    await r.w.commission.open(A, BRIEF, source_message_id="msg_0")
    await r.w.clock.advance(3 * DAY + 3600)
    [cand] = await r.followups.due_candidates(A, r.w.clock.now)
    assert (await r.w.bus.dispatch(A, "steward.snooze_followup",
                                   {"followup_id": cand.stable_id, "days": 2})).ok
    assert await r.followups.due_candidates(A, r.w.clock.now) == []
    await r.w.clock.advance(2 * DAY + 1)
    assert [c.stable_id for c in await r.followups.due_candidates(A, r.w.clock.now)] == [
        cand.stable_id]


async def test_parked_done_after_nudge() -> None:
    """先放放的跟进提过一次就了结，冷却过了也不再冒出来。"""
    r = rig()
    f = await r.followups.park(A, ref="msg_1", reason="回头看看机票", days=1)
    await r.w.clock.advance(DAY + 1)
    await r.followups.mark_nudged(A, [f.id], r.w.clock.now)
    assert (await r.docs.get_followup(A, f.id)).state == "done"  # type: ignore[union-attr]
    await r.w.clock.advance(30 * DAY)
    assert await r.followups.due_candidates(A, r.w.clock.now) == []


async def test_announced_commitment_and_overdue_do_not_resurface() -> None:
    """承诺到期与委托逾期当场说过就了结，不再每个冷却期冒出来一次。"""
    r = rig()
    r.w.events.on("agenda.CommitmentDue", r.followups.on_commitment_due, name="fu.c")
    r.w.events.on("steward.CommissionOverdue", r.followups.on_commission_overdue,
                  name="fu.o")
    due = datetime(2026, 12, 1, 20, 0, tzinfo=SH)
    await r.w.agenda.add_commitment(A, CommitmentDue("cmt_1", "给老王发报价单", due, "老王"))
    await emit(r, A, "agenda.CommitmentDue", {
        "commitment_id": "cmt_1", "direction": "owner_promised", "due_at": due.isoformat(),
        "phase": "before"})
    c = await r.w.commission.open(A, BRIEF, source_message_id="msg_0")
    await emit(r, A, "steward.CommissionOverdue", {
        "commission_id": c.id, "expect_by": r.w.clock.now.isoformat(), "revision": 1,
        "at": r.w.clock.now.isoformat()},
               commission_id=c.id)
    announced = await r.docs.followups(A)
    assert {f.kind for f in announced} >= {"commitment", "overdue"}
    assert all(f.state == "done" for f in announced if f.kind in ("commitment", "overdue"))
    await r.w.clock.advance(30 * DAY)
    kinds = {c.ref for c in await r.followups.due_candidates(A, r.w.clock.now)}
    assert "cmt_1" not in kinds
