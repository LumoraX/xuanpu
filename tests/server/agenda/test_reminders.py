"""提醒到点（验收 8）：准点送达、重启不丢、错过补一次并写明迟了多久、重复的只补一次、跨夏令时。"""

from __future__ import annotations

from datetime import datetime, timedelta
from typing import TYPE_CHECKING, Any
from zoneinfo import ZoneInfo

from server.contexts.agenda.application.store import AgendaStore
from tests.fakes.scheduler import FakeScheduler
from tests.fakes.scope import scope_for

if TYPE_CHECKING:
    from server.kernel.commands import CommandResult
    from server.kernel.notify.ports import Notification
    from tests.server.agenda.harness import Harness

A = scope_for("own_a")
HOUR = 3600.0


async def _set(h: Harness, at: datetime, text: str = "吃药", **extra: Any) -> CommandResult:
    """主人 A 设一条提醒。"""
    return await h.bus.dispatch(A, "agenda.set_reminder", {"at": at, "text": text, **extra})


def _sent(h: Harness) -> list[Notification]:
    """主人 A 收到的通知。"""
    return [n for owner, n, _ in h.notifier.sent if owner == "own_a"]


def _restart(h: Harness) -> FakeScheduler:
    """调度器停机后换一个新的（同一个存储）；停机期间时间照走。"""
    h.scheduler.close()
    return FakeScheduler(h.clock, h.storage, issuer=h.issuer)


async def test_reminder_fires_at_time(h: Harness) -> None:
    """排在两小时后：到点恰好送一条主人自己设的提醒，不写迟了；文档标 fired。"""
    h.install()
    made = await _set(h, h.now() + timedelta(hours=2))
    rid = made.data["id"]
    await h.tick(2 * HOUR - 1)
    assert _sent(h) == []
    await h.tick(1)
    (note,) = _sent(h)
    assert (note.kind, note.urgency, note.proactive, note.ref) == (
        "reminder", "interrupt", False, rid)
    assert "迟了" not in note.body
    doc = await AgendaStore(h.storage).get(A, "reminder", rid)
    assert doc is not None and doc.body["status"] == "fired"
    fired = await h.storage.read(A, types=["agenda.ReminderFired"])
    assert [e.payload["reminder_id"] for e in fired] == [rid]


async def test_reminder_survives_restart(h: Harness) -> None:
    """中途重启：新的调度器照样准点送达一次。"""
    h.install()
    await _set(h, h.now() + timedelta(hours=2))
    _restart(h)
    await h.tick(2 * HOUR)
    assert len(_sent(h)) == 1


async def test_missed_two_hours_fires_once_late(h: Harness) -> None:
    """停机错过两小时：重启后补一次，正文写「迟了 120 分钟」。"""
    h.install()
    await _set(h, h.now() + timedelta(hours=2))
    h.scheduler.close()
    await h.clock.advance(4 * HOUR)
    fresh = FakeScheduler(h.clock, h.storage, issuer=h.issuer)
    await fresh.fire_due()
    await h.settle()
    (note,) = _sent(h)
    assert "迟了 120 分钟" in note.body


async def test_daily_reminder_missed_three_days_fires_once(h: Harness) -> None:
    """每天 9 点的提醒停机三天：只补一次，下一次排在将来的当地 9 点。"""
    h.install()
    sh = ZoneInfo("Asia/Shanghai")
    nine = datetime(2026, 12, 1, 9, tzinfo=sh)
    await _set(h, nine, repeat="daily")
    h.scheduler.close()
    await h.clock.advance(3 * 24 * HOUR + 2 * HOUR)
    fresh = FakeScheduler(h.clock, h.storage, issuer=h.issuer)
    await fresh.fire_due()
    await h.settle()
    assert len(_sent(h)) == 1
    (timer,) = await fresh.pending(A, topic="agenda.reminder")
    assert timer.at > h.now()
    assert timer.at.astimezone(sh).hour == 9 and timer.at.astimezone(sh).date() == \
        datetime(2026, 12, 5).date()


async def test_daily_reminder_across_dst_keeps_wall_clock(h: Harness) -> None:
    """纽约每天 9 点的提醒跨 2027-03-14 夏令时：下一次仍是当地 9 点。"""
    h.install()
    ny = ZoneInfo("America/New_York")
    h.profiles.set("own_a", timezone="America/New_York")
    first = datetime(2027, 3, 13, 9, tzinfo=ny)
    made = await _set(h, first, repeat="daily")
    assert made.data["item"]["timezone"] == "America/New_York"
    await h.tick((first - h.now()).total_seconds())
    assert len(_sent(h)) == 1
    (timer,) = await h.scheduler.pending(A, topic="agenda.reminder")
    assert timer.at == datetime(2027, 3, 14, 9, tzinfo=ny)
    assert timer.at - first == timedelta(hours=23)


async def test_cancel_reminder_stops_timer_and_undo_rearms(h: Harness) -> None:
    """取消就不响；撤回取消重新排上，到点照样响。"""
    h.install()
    rid = (await _set(h, h.now() + timedelta(hours=1))).data["id"]
    cancelled = await h.bus.dispatch(A, "agenda.cancel_reminder", {"reminder_id": rid})
    assert await h.scheduler.pending(A, topic="agenda.reminder") == []
    assert cancelled.undo is not None and (await h.undo.undo(A, cancelled.undo.undo_id)).ok
    await h.tick(HOUR)
    assert [n.ref for n in _sent(h)] == [rid]


async def test_update_reminder_reschedules_and_undo(h: Harness) -> None:
    """改时间就改期；撤回改回原来的时间。"""
    h.install()
    at = h.now() + timedelta(hours=1)
    rid = (await _set(h, at)).data["id"]
    moved = await h.bus.dispatch(A, "agenda.update_reminder", {
        "reminder_id": rid, "at": at + timedelta(hours=2), "text": "吃药（饭后）"})
    assert moved.ok and moved.undo is not None
    (timer,) = await h.scheduler.pending(A, topic="agenda.reminder")
    assert timer.at == at + timedelta(hours=2)
    assert (await h.undo.undo(A, moved.undo.undo_id)).ok
    (timer,) = await h.scheduler.pending(A, topic="agenda.reminder")
    assert timer.at == at
    doc = await AgendaStore(h.storage).get(A, "reminder", rid)
    assert doc is not None and doc.body["title"] == "吃药"
