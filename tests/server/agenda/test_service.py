"""``AgendaService`` 与查询：主人隔离（验收 13）、管家带外来内容、拒绝怎么还原、今天与列表。"""

from __future__ import annotations

from datetime import datetime, timedelta
from typing import TYPE_CHECKING
from zoneinfo import ZoneInfo

import pytest

from server.kernel.connectors.sources import OutwardNotAllowed, ReauthRequired
from server.kernel.errors import NotFoundError, PermissionDeniedError
from server.kernel.scope import EXTERNAL_LABEL, Actor
from tests.fakes.scope import scope_for
from tests.fakes.sources import FakeCalendar

if TYPE_CHECKING:
    from tests.server.agenda.harness import Harness

A = scope_for("own_a")
B = scope_for("own_b")
BUTLER = A.as_actor(Actor("butler", "butler"))
SH = ZoneInfo("Asia/Shanghai")


async def test_owner_isolation_all_kinds(h: Harness) -> None:
    """验收 13：主人 B 拿 A 的任何标识都读不到、改不了。"""
    h.install()
    later = h.now() + timedelta(days=1)
    made = {
        "todo": await h.bus.dispatch(A, "agenda.create_todo", {"title": "甲"}),
        "event": await h.bus.dispatch(A, "agenda.create_event", {
            "title": "乙", "start": later, "end": later + timedelta(hours=1)}),
        "reminder": await h.bus.dispatch(A, "agenda.set_reminder", {"at": later, "text": "丙"}),
        "matter": await h.bus.dispatch(A, "agenda.create_matter", {"title": "丁"}),
        "commitment": await h.bus.dispatch(A, "agenda.record_commitment", {
            "title": "戊", "due_at": later}),
    }
    ids = {kind: result.data["id"] for kind, result in made.items()}
    attempts = [
        ("agenda.update_todo", {"todo_id": ids["todo"], "title": "x"}),
        ("agenda.complete_todo", {"todo_id": ids["todo"]}),
        ("agenda.delete_todo", {"todo_id": ids["todo"]}),
        ("agenda.update_event", {"event_id": ids["event"], "title": "x"}),
        ("agenda.delete_event", {"event_id": ids["event"]}),
        ("agenda.cancel_reminder", {"reminder_id": ids["reminder"]}),
        ("agenda.update_matter", {"matter_id": ids["matter"], "title": "x"}),
        ("agenda.archive_matter", {"matter_id": ids["matter"]}),
        ("agenda.close_commitment", {"commitment_id": ids["commitment"], "outcome": "kept"}),
        ("agenda.delete_commitment", {"commitment_id": ids["commitment"]}),
    ]
    for name, payload in attempts:
        with pytest.raises(NotFoundError):
            await h.bus.dispatch(B, name, payload)
    for query in ("agenda.list_todos", "agenda.list_events", "agenda.list_reminders",
                  "agenda.list_matters", "agenda.list_commitments", "agenda.list_invitations"):
        assert (await h.bus.query(B, query, {}))["items"] == [], query
    assert len((await h.bus.query(A, "agenda.list_todos", {}))["items"]) == 1


async def test_butler_create_external_label(h: Harness) -> None:
    """管家带外来内容新建：标签 external；不带来历去改：闸门拒，抛 PermissionDeniedError。"""
    agenda = h.install()
    todo = await agenda.create_todo(BUTLER, "邮件里说的事", label=EXTERNAL_LABEL)
    listed = (await h.bus.query(A, "agenda.list_todos", {}))["items"]
    assert [(t["ref"], t["trust"]) for t in listed] == [(todo.id, "external")]
    with pytest.raises(PermissionDeniedError):
        await agenda.update_todo(BUTLER, todo.id, title="被改了")
    mine = await agenda.update_todo(A, todo.id, title="主人改的")
    assert mine.title == "主人改的"


async def test_refused_maps_to_outward_not_allowed(h: Harness) -> None:
    """改有别人参与的外部日程：``AgendaApi`` 抛 OutwardNotAllowed。"""
    agenda = h.install()
    cal = FakeCalendar()
    h.sources.connect("own_a", "calendar", cal, primary=True)
    start = datetime(2026, 12, 2, 10, tzinfo=SH)
    theirs = cal.seed(A, title="周会", start=start, end=start + timedelta(hours=1),
                      attendees=("x@y.com",))
    with pytest.raises(OutwardNotAllowed):
        await agenda.update_event(A, f"ext:fake.calendar:{theirs.external_id}",
                                  title="改名")


async def test_api_create_event_with_guest_returns_hold(h: Harness) -> None:
    """``AgendaApi.create_event`` 带了别人：交回只有主人的占位日程。"""
    agenda = h.install()
    start = datetime(2026, 12, 2, 9, tzinfo=SH)
    hold = await agenda.create_event(A, "对预算", start, start + timedelta(hours=1),
                                     attendees=("老张",))
    assert hold.title == "（待约）对预算" and hold.attendees == ()
    drafts = (await h.bus.query(A, "agenda.list_invitations", {"status": "drafted"}))["items"]
    assert [d["attendees"] for d in drafts] == [["老张"]]


async def test_today_lists_overdue_and_unavailable(h: Harness) -> None:
    """``agenda.today``：逾期待办标出；一家日历读不到时写明是哪一家，另一家照样在。"""
    h.install()
    good, bad = FakeCalendar(source_id="good.calendar"), FakeCalendar(source_id="bad.calendar")
    h.sources.connect("own_a", "calendar", good, primary=True)
    h.sources.connect("own_a", "calendar", bad)
    start = datetime(2026, 12, 1, 15, tzinfo=SH)
    good.seed(A, title="下午的会", start=start, end=start + timedelta(hours=1))
    await h.bus.dispatch(A, "agenda.create_todo", {"title": "昨天该交的",
                                                   "due": h.now() - timedelta(days=1)})
    bad.fail_next(ReauthRequired("conn_bad"))
    today = await h.bus.query(A, "agenda.today", {})
    assert today["date"] == "2026-12-01" and today["timezone"] == "Asia/Shanghai"
    assert [e["title"] for e in today["events"]] == ["下午的会"]
    assert [(t["title"], t["overdue"]) for t in today["todos_due"]] == [("昨天该交的", True)]
    assert today["unavailable_sources"] == ["bad.calendar"]


async def test_sync_status_and_conflicts_query(h: Harness) -> None:
    """``agenda.conflicts`` 用缺省阈值 30 分钟；``agenda.sync_status`` 列出没写进去的。"""
    h.install()
    start = datetime(2026, 12, 2, 8, 30, tzinfo=SH)
    await h.bus.dispatch(A, "agenda.create_event", {"title": "一", "start": start,
                                                    "end": start + timedelta(minutes=20)})
    await h.bus.dispatch(A, "agenda.create_event", {"title": "二",
                                                    "start": start + timedelta(minutes=30),
                                                    "end": start + timedelta(hours=1)})
    found = await h.bus.query(A, "agenda.conflicts", {"start": start - timedelta(hours=1),
                                                      "end": start + timedelta(hours=3)})
    assert [(c["kind"], c["gap_minutes"]) for c in found["items"]] == [("tight", 10)]
    assert (await h.bus.query(A, "agenda.sync_status", {})) == {"pending": []}


async def test_list_events_carries_busy(h: Harness) -> None:
    """``AgendaApi.list_events`` 带出忙闲（契约稿第 5 节）：外部日程标空闲的为假，本地日程恒为真。"""
    agenda = h.install()
    calendar = FakeCalendar()
    h.sources.connect("own_a", "calendar", calendar, primary=True)
    start = datetime(2026, 12, 2, 9, tzinfo=SH)
    free = calendar.seed(A, title="空闲", start=start, end=start + timedelta(hours=1), busy=False)
    local = await agenda.create_event(A, "本地", start, start + timedelta(hours=1))
    assert local.busy is True
    events = await agenda.list_events(A, start, start + timedelta(hours=1))
    busy = {e.id: e.busy for e in events}
    assert busy == {f"ext:fake.calendar:{free.external_id}": False, local.id: True}
