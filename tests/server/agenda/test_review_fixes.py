"""合并评审提的问题：恢复不能绕过 R1、写超时不在正本里多写一份、描述不丢、拒绝时拟的草稿能撤回、
提醒的几处边界。
"""

from __future__ import annotations

import json
from dataclasses import replace
from datetime import timedelta
from typing import TYPE_CHECKING, Any

import anyio
import pytest

from server.contexts.agenda.application.store import AgendaStore
from server.contexts.agenda.domain.errors import AgendaRuleError
from server.kernel.config_sections.agenda import AgendaSection
from server.kernel.scope import EXTERNAL_LABEL
from tests.fakes.scope import scope_for
from tests.fakes.sources import FakeCalendar, FakeTodos

if TYPE_CHECKING:
    from server.kernel.commands import CommandResult
    from server.kernel.connectors.sources import ExternalTodo, TodoDraft
    from server.kernel.scope import Scope
    from tests.server.agenda.harness import Harness

A = scope_for("own_a")


async def _do(h: Harness, name: str, payload: dict[str, Any], **kw: Any) -> CommandResult:
    """以主人 A 的身份派发。"""
    return await h.bus.dispatch(A, name, payload, **kw)


async def test_restore_with_external_label_cannot_overwrite(h: Harness) -> None:
    """评审探针：外来内容改不了的待办，也不能借 restore_item 用快照覆盖（闸门按 R1 拒）。"""
    h.install()
    tid = (await _do(h, "agenda.create_todo", {"title": "主人的待办"})).data["id"]
    assert not (await _do(h, "agenda.update_todo", {"todo_id": tid, "title": "被改"},
                          labels=[EXTERNAL_LABEL])).ok
    doc = await AgendaStore(h.storage).get(A, "todo", tid)
    assert doc is not None
    body = {**doc.body, "title": "注入的标题"}
    snapshot = json.dumps({"origin": "local", "body": body, "trust": "owner"})
    result = await _do(h, "agenda.restore_item", {"kind": "todo", "item_id": tid,
                                                  "snapshot": snapshot},
                       labels=[EXTERNAL_LABEL])
    assert result.ok is False and result.decision_id is not None
    after = await AgendaStore(h.storage).get(A, "todo", tid)
    assert after is not None and after.body == doc.body and after.label.trust == "owner"


async def test_restore_ignores_snapshot_sync_fields(h: Harness) -> None:
    """快照里的同步字段不作数：没连正本恢复成只在本地；连着正本时按当前正本排重试。"""
    h.install()
    tid = (await _do(h, "agenda.create_todo", {"title": "删了再恢复"})).data["id"]
    gone = await _do(h, "agenda.delete_todo", {"todo_id": tid})
    assert gone.undo is not None
    doc_body = json.loads(h.undo.entries[gone.undo.undo_id].inverse["snapshot"])["body"]
    forged = {**doc_body, "sync": "pending_push", "target_source": "evil.todo", "attempts": 9}
    snapshot = json.dumps({"origin": "local", "body": forged, "trust": "owner"})
    assert (await _do(h, "agenda.restore_item", {"kind": "todo", "item_id": tid,
                                                 "snapshot": snapshot})).ok
    doc = await AgendaStore(h.storage).get(A, "todo", tid)
    assert doc is not None and (doc.body["sync"], doc.body["target_source"]) == ("local", None)
    assert await h.scheduler.pending(A, topic="agenda.sync") == []
    h.sources.connect("own_a", "todo", FakeTodos(), primary=True)
    assert (await _do(h, "agenda.restore_item", {"kind": "todo", "item_id": tid,
                                                 "snapshot": snapshot})).ok
    doc = await AgendaStore(h.storage).get(A, "todo", tid)
    assert doc is not None
    assert (doc.body["sync"], doc.body["target_source"], doc.body["attempts"]) == (
        "pending_push", "fake.todo", 1)


class SlowTodos(FakeTodos):
    """第一次建待办时来源那边建好了，但回得太慢（写超时）。"""

    def __init__(self) -> None:
        """第一次慢。"""
        super().__init__()
        self.slow = True

    async def create_todo(self, scope: Scope, draft: TodoDraft) -> ExternalTodo:
        """先建好，第一次再拖一秒才回。"""
        made = await super().create_todo(scope, draft)
        if self.slow:
            self.slow = False
            await anyio.sleep(1)
        return made


async def test_timeout_then_retry_does_not_duplicate(h: Harness) -> None:
    """评审探针：写超时后正本其实已经建好了，重试认领那一份，不再建第二份。"""
    base = h.ports
    h.ports = lambda: replace(  # type: ignore[method-assign]
        base(), settings=AgendaSection(source_write_timeout_seconds=0.05))
    h.install()
    todos = SlowTodos()
    h.sources.connect("own_a", "todo", todos, primary=True)
    made = await _do(h, "agenda.create_todo", {"title": "订票"})
    doc = await AgendaStore(h.storage).get(A, "todo", made.data["id"])
    assert doc is not None and doc.body["last_error_code"] == "timeout"
    await h.tick(61)
    assert [t.title for t in await todos.list_todos(A)] == ["订票"]
    links = await AgendaStore(h.storage).all(A, "link")
    assert [d.body["local_id"] for d in links] == [made.data["id"]]


async def test_description_kept_with_primary(h: Harness) -> None:
    """连着正本时主人写的描述不丢：记在链接上，视图里给出；改描述也记在链接上，撤回改回。"""
    h.install()
    h.sources.connect("own_a", "todo", FakeTodos(), primary=True)
    cal = FakeCalendar()
    h.sources.connect("own_a", "calendar", cal, primary=True)
    todo = await _do(h, "agenda.create_todo", {"title": "报销", "description": "发票在抽屉里"})
    assert todo.data["item"]["description"] == "发票在抽屉里"
    listed = (await h.bus.query(A, "agenda.list_todos", {}))["items"]
    assert [t["description"] for t in listed] == ["发票在抽屉里"]
    start = h.now() + timedelta(days=1)
    event = await _do(h, "agenda.create_event", {
        "title": "看房", "start": start, "end": start + timedelta(hours=1),
        "description": "带上身份证", "timezone": "Asia/Shanghai"})
    events = (await h.bus.query(A, "agenda.list_events", {
        "start": start - timedelta(hours=1), "end": start + timedelta(hours=2)}))["items"]
    assert [(e["description"], e["timezone"]) for e in events] == [("带上身份证",
                                                                    "Asia/Shanghai")]
    edited = await _do(h, "agenda.update_event", {"event_id": event.data["id"],
                                                  "description": "带上身份证和合同"})
    assert edited.ok and edited.data["item"]["description"] == "带上身份证和合同"
    assert edited.undo is not None and (await h.undo.undo(A, edited.undo.undo_id)).ok
    link = await AgendaStore(h.storage).get(A, "link", event.data["id"])
    assert link is not None and link.body["description"] == "带上身份证"


async def test_refused_reschedule_draft_can_be_undone(h: Harness) -> None:
    """改有别人参与的日程被拒时拟的改期草稿，拒绝结果也带撤回句柄，撤回就丢弃它。"""
    h.install()
    cal = FakeCalendar()
    h.sources.connect("own_a", "calendar", cal, primary=True)
    start = h.now() + timedelta(days=1)
    theirs = cal.seed(A, title="周会", start=start, end=start + timedelta(hours=1),
                      attendees=("x@y.com",))
    result = await _do(h, "agenda.update_event", {
        "event_id": f"ext:fake.calendar:{theirs.external_id}", "start": start + timedelta(
            hours=1), "end": start + timedelta(hours=2)})
    assert result.ok is False and result.undo is not None
    assert (await h.undo.undo(A, result.undo.undo_id)).ok
    draft = await AgendaStore(h.storage).get(A, "invitation", result.data["invitation_id"])
    assert draft is not None and draft.body["status"] == "discarded"


async def test_reminder_edges(h: Harness) -> None:
    """已经过去的时间设不了提醒；取消了的提醒改时间不会悄悄复活。"""
    h.install()
    with pytest.raises(AgendaRuleError, match="过去"):
        await _do(h, "agenda.set_reminder", {"at": h.now() - timedelta(hours=1), "text": "晚了"})
    rid = (await _do(h, "agenda.set_reminder", {"at": h.now() + timedelta(hours=1),
                                                "text": "开会"})).data["id"]
    await _do(h, "agenda.cancel_reminder", {"reminder_id": rid})
    with pytest.raises(AgendaRuleError, match="已经取消"):
        await _do(h, "agenda.update_reminder", {"reminder_id": rid,
                                                "at": h.now() + timedelta(hours=2)})
    assert await h.scheduler.pending(A, topic="agenda.reminder") == []


async def test_stale_reminder_timer_is_skipped(h: Harness) -> None:
    """早于提醒现在时间的旧定时到点：不响，等真正的时间再响。"""
    h.install()
    rid = (await _do(h, "agenda.set_reminder", {"at": h.now() + timedelta(hours=1),
                                                "text": "吃药"})).data["id"]
    await h.scheduler.schedule(A, key="stale", at=h.now() + timedelta(minutes=10),
                               topic="agenda.reminder", payload={"reminder_id": rid})
    await h.tick(600)
    assert h.notifier.sent == []
    await h.tick(3000)
    assert [n.ref for _, n, _ in h.notifier.sent] == [rid]
