"""第 2 波 I1：事务用上连接的新能力（L4 ← L5）与带来历的修改（L4 B2）。

- 新建带稳定的 ``client_id``（本地 id）、主人写的描述（``notes``）与时区（没给取主人的）；
- 写超时后重试不在正本里多一份：来源按 ``client_id`` 去重时，正本那边被改过也认得出；
- 改、删外部日程前用 ``get_event`` 按 id 取，不再在一个时间窗口里找；
- ``AgendaApi.update_todo``、``update_event``、``complete_todo`` 带标签与来源交给闸门，外部内容引出的
  修改被 R1 拦下。
"""

from __future__ import annotations

from dataclasses import replace
from datetime import datetime, timedelta
from typing import TYPE_CHECKING, Any
from zoneinfo import ZoneInfo

import anyio
import pytest

from server.contexts.agenda.application.store import AgendaStore
from server.kernel.config_sections.agenda import AgendaSection
from server.kernel.connectors.sources import EventPatch
from server.kernel.errors import PermissionDeniedError
from server.kernel.gate.ports import Origin
from server.kernel.scope import EXTERNAL_LABEL, OWNER_LABEL, Actor
from tests.fakes.scope import scope_for
from tests.fakes.sources import FakeCalendar, FakeTodos

if TYPE_CHECKING:
    from server.kernel.commands import CommandResult
    from server.kernel.connectors.sources import EventDraft, ExternalEvent
    from server.kernel.gate.ports import GateRequest
    from server.kernel.scope import Scope
    from tests.server.agenda.harness import Harness

A = scope_for("own_a")
BUTLER = A.as_actor(Actor("butler", "butler"))
SH = ZoneInfo("Asia/Shanghai")
NINE = datetime(2026, 12, 2, 9, tzinfo=SH)


async def _do(h: Harness, name: str, payload: dict[str, Any]) -> CommandResult:
    """以主人 A 的身份派发。"""
    return await h.bus.dispatch(A, name, payload)


def _short_writes(h: Harness) -> None:
    """写正本限时改成 0.05 秒，让慢来源算超时。"""
    base = h.ports
    h.ports = lambda: replace(  # type: ignore[method-assign]
        base(), settings=AgendaSection(source_write_timeout_seconds=0.05))


class SlowCalendar(FakeCalendar):
    """第一次建日程时来源那边建好了，但回得太慢（写超时）。"""

    def __init__(self) -> None:
        """第一次慢。"""
        super().__init__()
        self.slow = True

    async def create_event(self, scope: Scope, draft: EventDraft) -> ExternalEvent:
        """先建好，第一次再拖一秒才回。"""
        made = await super().create_event(scope, draft)
        if self.slow:
            self.slow = False
            await anyio.sleep(1)
        return made


def _last_request(h: Harness, action: str) -> GateRequest:
    """闸门最后一次判定这条命令时收到的请求。"""
    requests = [d.request for d in h.gate.decisions.values() if d.request.action == action]
    assert requests, action
    return requests[-1]


# ---- 新建带幂等键、描述与时区 ----

async def test_create_event_sends_client_id_and_timezone(h: Harness) -> None:
    """新建日程：带 ``client_id``、描述与时区；没给时区取主人的。"""
    h.install()
    cal = FakeCalendar()
    h.sources.connect("own_a", "calendar", cal, primary=True)
    assert (await _do(h, "agenda.create_event", {
        "title": "看房", "start": NINE, "end": NINE + timedelta(hours=1),
        "description": "带上身份证"})).ok
    assert (await _do(h, "agenda.create_event", {
        "title": "电话", "start": NINE + timedelta(hours=3), "end": NINE + timedelta(hours=4),
        "timezone": "America/New_York"})).ok
    first, second = cal.drafts
    assert first.client_id and second.client_id and first.client_id != second.client_id
    assert (first.notes, first.timezone) == ("带上身份证", "Asia/Shanghai")
    assert (second.notes, second.timezone) == (None, "America/New_York")


async def test_create_todo_sends_client_id_and_notes(h: Harness) -> None:
    """新建待办：带 ``client_id`` 与主人写的描述；视图里描述照样给出。"""
    h.install()
    todos = FakeTodos()
    h.sources.connect("own_a", "todo", todos, primary=True)
    made = await _do(h, "agenda.create_todo", {"title": "报销", "description": "发票在抽屉里"})
    (draft,) = todos.drafts
    assert draft.client_id and draft.notes == "发票在抽屉里"
    assert made.data["item"]["description"] == "发票在抽屉里"


async def test_create_retry_does_not_duplicate(h: Harness) -> None:
    """写超时后正本那边其实建好了、还被主人在原处改了名：重试按 ``client_id`` 认出那一份，不再建第二份。"""
    _short_writes(h)
    h.install()
    cal = SlowCalendar()
    h.sources.connect("own_a", "calendar", cal, primary=True)
    made = await _do(h, "agenda.create_event", {"title": "评审", "start": NINE,
                                                "end": NINE + timedelta(hours=1)})
    local = made.data["id"]
    doc = await AgendaStore(h.storage).get(A, "event", local)
    assert doc is not None and doc.body["last_error_code"] == "timeout"
    (landed,) = await cal.list_events(A, start=NINE, end=NINE + timedelta(hours=1))
    await cal.update_event(A, landed.external_id, EventPatch(start=NINE + timedelta(minutes=30),
                                                              end=NINE + timedelta(hours=2)))
    await h.tick(61)
    events = await cal.list_events(A, start=NINE - timedelta(hours=1),
                                   end=NINE + timedelta(hours=3))
    assert [e.external_id for e in events] == [landed.external_id]
    assert {d.client_id for d in cal.drafts} == {local}
    links = await AgendaStore(h.storage).all(A, "link")
    assert [d.body["local_id"] for d in links] == [local]


async def test_edit_while_pending_after_timeout_pushes_latest(h: Harness) -> None:
    """写超时、正本那边已建好旧标题；主人改了标题再重试：认领那一份并改成新标题。"""
    _short_writes(h)
    h.install()
    cal = SlowCalendar()
    h.sources.connect("own_a", "calendar", cal, primary=True)
    local = (await _do(h, "agenda.create_event", {
        "title": "初稿", "start": NINE, "end": NINE + timedelta(hours=1)})).data["id"]
    assert (await _do(h, "agenda.update_event", {"event_id": local, "title": "定稿"})).ok
    await h.tick(61)
    events = await cal.list_events(A, start=NINE, end=NINE + timedelta(hours=1))
    assert [e.title for e in events] == ["定稿"]


# ---- 按 id 取外部日程 ----

async def test_update_far_event_uses_get_event(h: Harness) -> None:
    """五年后的外部日程也改得了：按 id 取（``get_event``），不在时间窗口里找。"""
    h.install()
    cal = FakeCalendar()
    h.sources.connect("own_a", "calendar", cal, primary=True)
    far = NINE + timedelta(days=5 * 365)
    seeded = cal.seed(A, title="年会", start=far, end=far + timedelta(hours=2))
    ref = f"ext:fake.calendar:{seeded.external_id}"
    result = await _do(h, "agenda.update_event", {"event_id": ref, "title": "五年后的年会"})
    assert result.ok and result.data["item"]["title"] == "五年后的年会"


async def test_remote_description_sent_and_kept(h: Harness) -> None:
    """改外部日程、待办的描述：交给来源（``notes``），本地链接也留着，视图里给出。"""
    h.install()
    cal, todos = FakeCalendar(), FakeTodos()
    h.sources.connect("own_a", "calendar", cal, primary=True)
    h.sources.connect("own_a", "todo", todos, primary=True)
    event = cal.seed(A, title="体检", start=NINE, end=NINE + timedelta(hours=1))
    todo = todos.seed(A, title="交房租")
    edited = await _do(h, "agenda.update_event", {
        "event_id": f"ext:fake.calendar:{event.external_id}", "description": "空腹"})
    assert edited.ok and edited.data["item"]["description"] == "空腹"
    assert cal.patches[-1][1].notes == "空腹"
    done = await _do(h, "agenda.update_todo", {
        "todo_id": f"ext:fake.todo:{todo.external_id}", "description": "转给房东"})
    assert done.ok and done.data["item"]["description"] == "转给房东"
    assert todos.patches[-1][1].notes == "转给房东"


# ---- 带来历的修改（L4 B2）----

async def test_update_todo_records_label_and_origin(h: Harness) -> None:
    """管家带主人标签与 ``butler_drafted`` 改、完成待办与改日程：闸门收到的就是这些，放行。"""
    agenda = h.install()
    todo = await agenda.create_todo(A, "写周报")
    event = await agenda.create_event(A, "复盘", NINE, NINE + timedelta(hours=1))
    honest: dict[str, Any] = {"labels": [OWNER_LABEL], "origin": Origin.BUTLER_DRAFTED}
    assert (await agenda.update_todo(BUTLER, todo.id, title="写月报", **honest)).title == "写月报"
    assert (await agenda.complete_todo(BUTLER, todo.id, **honest)).status == "done"
    moved = await agenda.update_event(BUTLER, event.id, title="周复盘", **honest)
    assert moved.title == "周复盘"
    for action in ("agenda.update_todo", "agenda.complete_todo", "agenda.update_event"):
        request = _last_request(h, action)
        assert (request.input_labels, request.origin) == ((OWNER_LABEL,), Origin.BUTLER_DRAFTED)


async def test_non_owner_cannot_claim_owner_said(h: Harness) -> None:
    """管家经 ``AgendaApi`` 报「主人说的」：直接拒绝、不派发，留痕里不会出现主人没说过的话。"""
    agenda = h.install()
    todo = await agenda.create_todo(A, "写周报")
    before = len(h.gate.decisions)
    with pytest.raises(PermissionDeniedError, match="主人本人"):
        await agenda.update_todo(BUTLER, todo.id, title="改了", labels=[OWNER_LABEL],
                                 origin=Origin.OWNER_SAID)
    assert len(h.gate.decisions) == before
    (kept,) = await agenda.list_todos(A)
    assert kept.title == "写周报"


async def test_empty_labels_count_as_external(h: Harness) -> None:
    """管家给了空标签：与命令总线一样按含外部内容算，来源记 ``external_derived``，修改被 R1 拦下。"""
    agenda = h.install()
    todo = await agenda.create_todo(A, "写周报")
    with pytest.raises(PermissionDeniedError):
        await agenda.update_todo(BUTLER, todo.id, title="改了", labels=[])
    request = _last_request(h, "agenda.update_todo")
    assert (request.input_labels, request.origin) == ((EXTERNAL_LABEL,),
                                                       Origin.EXTERNAL_DERIVED)


async def test_external_update_stopped_by_gate(h: Harness) -> None:
    """外部内容引出的修改（只给标签，来源按标签定为 ``external_derived``）：闸门 R1 拦下，待办不变。"""
    agenda = h.install()
    todo = await agenda.create_todo(A, "主人的待办")
    event = await agenda.create_event(A, "主人的日程", NINE, NINE + timedelta(hours=1))
    with pytest.raises(PermissionDeniedError):
        await agenda.update_todo(BUTLER, todo.id, title="被改了", labels=[EXTERNAL_LABEL])
    with pytest.raises(PermissionDeniedError):
        await agenda.complete_todo(BUTLER, todo.id, labels=[EXTERNAL_LABEL])
    with pytest.raises(PermissionDeniedError):
        await agenda.update_event(BUTLER, event.id, title="被改了", labels=[EXTERNAL_LABEL])
    request = _last_request(h, "agenda.update_todo")
    assert (request.input_labels, request.origin) == ((EXTERNAL_LABEL,),
                                                       Origin.EXTERNAL_DERIVED)
    decisions = [d for d in h.gate.decisions.values() if d.request.scope.actor.kind == "butler"]
    assert {d.rule for d in decisions} == {"R1"}
    (kept,) = await agenda.list_todos(A)
    assert (kept.title, kept.status) == ("主人的待办", "open")
