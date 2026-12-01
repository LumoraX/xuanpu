"""日程命令：产品例子里的撞车、以哪家为准、不动别人、恢复。"""

from __future__ import annotations

from datetime import datetime
from typing import TYPE_CHECKING, Any
from zoneinfo import ZoneInfo

from server.contexts.agenda.application.reader import AgendaReader
from server.contexts.agenda.application.store import AgendaStore
from tests.fakes.scope import scope_for
from tests.fakes.sources import FakeCalendar, FakeTodos

if TYPE_CHECKING:
    from server.kernel.commands import CommandResult
    from server.kernel.connectors.sources import EventPatch, ExternalEvent
    from server.kernel.scope import Scope
    from tests.server.agenda.harness import Harness

A = scope_for("own_a")
SH = ZoneInfo("Asia/Shanghai")


def at(hour: int, minute: int = 0, day: int = 2) -> datetime:
    """上海 2026-12-<day> 的某个钟点。"""
    return datetime(2026, 12, day, hour, minute, tzinfo=SH)


class CountingCalendar(FakeCalendar):
    """数一数 ``update_event`` 被调了几次的假日历。"""

    def __init__(self, **kwargs: Any) -> None:
        """同 ``FakeCalendar``。"""
        super().__init__(**kwargs)
        self.updates = 0

    async def update_event(self, scope: Scope, external_id: str,
                           patch: EventPatch) -> ExternalEvent:
        """记一次再照常办。"""
        self.updates += 1
        return await super().update_event(scope, external_id, patch)


async def _do(h: Harness, name: str, payload: dict[str, Any]) -> CommandResult:
    """以主人 A 的身份派发。"""
    return await h.bus.dispatch(A, name, payload)


async def _event(h: Harness, title: str, start: datetime, end: datetime,
                 **extra: Any) -> CommandResult:
    """建一条日程。"""
    return await _do(h, "agenda.create_event", {"title": title, "start": start, "end": end,
                                                **extra})


async def test_product_example_conflicts(h: Harness) -> None:
    """验收 1：8:30–8:50 之后建 9:00–10:00 报 tight 10；挪到 9:30 不撞；再建 9:45 报 overlap。"""
    h.install()
    first = (await _event(h, "八点半的会", at(8, 30), at(8, 50))).data["id"]
    made = await _event(h, "跟老张对预算", at(9), at(10))
    second = made.data["id"]
    assert made.data["conflicts"] == [{"kind": "tight", "first_ref": first,
                                       "second_ref": second, "gap_minutes": 10}]
    moved = await _do(h, "agenda.update_event", {"event_id": second, "start": at(9, 30),
                                                 "end": at(10, 30)})
    assert moved.ok and moved.data["conflicts"] == []
    third = await _event(h, "插进来的", at(9, 45), at(10, 15))
    assert third.data["conflicts"] == [{"kind": "overlap", "first_ref": second,
                                        "second_ref": third.data["id"], "gap_minutes": None}]
    logged = await h.storage.read(A, types=["agenda.EventScheduled"])
    assert logged[-1].payload["conflicts"] == third.data["conflicts"]
    assert logged[1].payload["conflicts"][0]["gap_minutes"] == 10


async def test_calendar_primary_google_and_todo_feishu(h: Harness) -> None:
    """验收 4：日历写 Google、待办写飞书，各写到各的。"""
    h.install()
    google_cal, feishu_cal = FakeCalendar(source_id="google.calendar"), \
        FakeCalendar(source_id="feishu.calendar")
    feishu_todo, google_todo = FakeTodos(source_id="feishu.todo"), \
        FakeTodos(source_id="google.todo")
    h.sources.connect("own_a", "calendar", google_cal, primary=True)
    h.sources.connect("own_a", "calendar", feishu_cal)
    h.sources.connect("own_a", "todo", feishu_todo, primary=True)
    h.sources.connect("own_a", "todo", google_todo)
    event = await _event(h, "评审", at(14), at(15))
    todo = await _do(h, "agenda.create_todo", {"title": "写纪要"})
    assert event.data["id"].startswith("ext:google.calendar:")
    assert todo.data["id"].startswith("ext:feishu.todo:")
    span = (at(0), at(23))
    assert len(await google_cal.list_events(A, start=span[0], end=span[1])) == 1
    assert await feishu_cal.list_events(A, start=span[0], end=span[1]) == []
    assert len(await feishu_todo.list_todos(A)) == 1 and await google_todo.list_todos(A) == []


async def test_attendees_make_hold_and_draft(h: Harness) -> None:
    """验收 6 前半：带别人建日程只建主人的占位与一份草稿；撤回后占位没了、草稿丢弃。"""
    h.install()
    cal = FakeCalendar()
    h.sources.connect("own_a", "calendar", cal, primary=True)
    made = await _event(h, "跟老张对预算", at(9), at(10), attendees="老张, 我")
    assert made.ok and made.data["message"] == "邀请拟好了，请你自己发"
    held = await cal.list_events(A, start=at(0), end=at(23))
    assert [(e.title, e.attendees) for e in held] == [("（待约）跟老张对预算", ())]
    drafts = await AgendaStore(h.storage).all(A, "invitation")
    assert [(d.id, d.body["attendees"], d.body["status"]) for d in drafts] == [
        (made.data["invitation_id"], ["老张"], "drafted")]
    assert drafts[0].body["hold_event_ref"] == made.data["id"]
    assert made.undo is not None and (await h.undo.undo(A, made.undo.undo_id)).ok
    assert await cal.list_events(A, start=at(0), end=at(23)) == []
    after = await AgendaStore(h.storage).get(A, "invitation", made.data["invitation_id"])
    assert after is not None and after.body["status"] == "discarded"


async def test_create_event_with_only_owner_attendee(h: Harness) -> None:
    """参与人只有主人自己（「我」、显示名）：正常建，没有草稿。"""
    h.install()
    made = await _event(h, "自己的时间", at(9), at(10), attendees=["我", "主人"])
    assert made.ok and "invitation_id" not in made.data
    assert await AgendaStore(h.storage).all(A, "invitation") == []


async def test_external_event_with_others_refused(h: Harness) -> None:
    """验收 6 后半：改一条有别人参与的外部日程被拒，来源的 update_event 没被调用，多一份改期草稿。"""
    h.install()
    cal = CountingCalendar()
    h.sources.connect("own_a", "calendar", cal, primary=True)
    theirs = cal.seed(A, title="周会", start=at(10), end=at(11),
                      attendees=("lao.zhang@x.com",), organizer_is_owner=False)
    ref = f"ext:fake.calendar:{theirs.external_id}"
    result = await _do(h, "agenda.update_event", {"event_id": ref, "start": at(11),
                                                  "end": at(12)})
    assert result.ok is False and result.data["refused"] == "others"
    assert cal.updates == 0
    draft = await AgendaStore(h.storage).get(A, "invitation", result.data["invitation_id"])
    assert draft is not None and draft.body["hold_event_ref"] == ref
    assert (await _do(h, "agenda.delete_event", {"event_id": ref})).data["refused"] == "others"


async def test_update_event_end_before_start_rejected(h: Harness) -> None:
    """改完结束不晚于开始：拒绝，文档不变。"""
    h.install()
    ref = (await _event(h, "会", at(9), at(10))).data["id"]
    bad = await _do(h, "agenda.create_event", {"title": "x", "start": at(9), "end": at(9)})
    assert bad.ok is False
    try:
        await _do(h, "agenda.update_event", {"event_id": ref, "end": at(8)})
    except ValueError as exc:
        assert "结束" in str(exc)
    else:
        raise AssertionError("应当拒绝")
    doc = await AgendaStore(h.storage).get(A, "event", ref)
    assert doc is not None and doc.version == 1


async def test_delete_and_restore_event(h: Harness) -> None:
    """删本地日程再撤回：原样回来；撤回修改回旧值。"""
    h.install()
    ref = (await _event(h, "会", at(9), at(10), attendees="我")).data["id"]
    edited = await _do(h, "agenda.update_event", {"event_id": ref, "title": "改名的会"})
    assert edited.undo is not None and (await h.undo.undo(A, edited.undo.undo_id)).ok
    before = await AgendaStore(h.storage).get(A, "event", ref)
    assert before is not None and before.body["title"] == "会"
    gone = await _do(h, "agenda.delete_event", {"event_id": ref})
    assert gone.undo is not None
    views, _ = await AgendaReader(h.ports).list_events(A, at(0), at(23))
    assert views == []
    assert (await h.undo.undo(A, gone.undo.undo_id)).ok
    back = await AgendaStore(h.storage).get(A, "event", ref)
    assert back is not None and back.body == before.body


async def test_external_event_owner_only_updates_and_undo(h: Harness) -> None:
    """只有主人的外部日程：改写进来源，撤回改回旧时间。"""
    h.install()
    cal = FakeCalendar()
    h.sources.connect("own_a", "calendar", cal, primary=True)
    ref = (await _event(h, "专注", at(13), at(14))).data["id"]
    moved = await _do(h, "agenda.update_event", {"event_id": ref, "start": at(15),
                                                 "end": at(16)})
    assert moved.ok and moved.undo is not None
    assert [e.start for e in await cal.list_events(A, start=at(0), end=at(23))] == [at(15)]
    assert (await h.undo.undo(A, moved.undo.undo_id)).ok
    assert [e.start for e in await cal.list_events(A, start=at(0), end=at(23))] == [at(13)]
    assert datetime.fromisoformat(moved.data["item"]["start"]) == at(15)
