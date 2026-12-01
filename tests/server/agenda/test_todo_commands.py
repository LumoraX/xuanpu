"""待办命令：没连只存本地、以正本为准、写不进去存本地并告诉主人、撤回、外来内容、别人的待办。"""

from __future__ import annotations

from datetime import timedelta
from typing import TYPE_CHECKING, Any

import pytest

from server.contexts.agenda.application.reader import AgendaReader
from server.contexts.agenda.application.store import AgendaStore
from server.contexts.agenda.domain.errors import AgendaRuleError
from server.kernel.connectors.sources import SourceWriteFailed
from server.kernel.scope import EXTERNAL_LABEL
from tests.fakes.scope import scope_for
from tests.fakes.sources import FakeTodos

if TYPE_CHECKING:
    from server.kernel.commands import CommandResult
    from tests.server.agenda.harness import Harness

A = scope_for("own_a")


async def _do(h: Harness, name: str, payload: dict[str, Any], **kw: Any) -> CommandResult:
    """以主人 A 的身份派发一条命令。"""
    return await h.bus.dispatch(A, name, payload, **kw)


async def _todos(h: Harness) -> list[str]:
    """合并视图里主人 A 的待办引用。"""
    views, _ = await AgendaReader(h.ports).list_todos(A)
    return [v.ref for v in views]


async def _events(h: Harness, type_: str) -> list[dict[str, Any]]:
    """事件日志里某一类事件的 payload。"""
    return [e.payload for e in await h.storage.read(A, types=[type_])]


async def test_create_todo_local_when_no_primary(h: Harness) -> None:
    """验收 3：没有正本时只存本地，列表只有本地这一条。"""
    h.install()
    result = await _do(h, "agenda.create_todo", {"title": "交报告", "due": h.now() + timedelta(
        days=1)})
    assert result.ok and result.undo is not None
    ref = result.data["id"]
    assert ref.startswith("td_") and result.data["item"]["sync"] == "local"
    assert await _todos(h) == [ref]
    assert (await _events(h, "agenda.TodoCreated"))[0]["todo_id"] == ref


async def test_create_todo_writes_primary(h: Harness) -> None:
    """验收 4（待办）：正本连着就写进正本，本地只留链接，合并视图只有一条。"""
    h.install()
    todos = FakeTodos()
    h.sources.connect("own_a", "todo", todos, primary=True)
    result = await _do(h, "agenda.create_todo", {"title": "买菜"})
    ref = result.data["id"]
    assert ref.startswith("ext:fake.todo:")
    assert [t.title for t in await todos.list_todos(A)] == ["买菜"]
    assert await AgendaStore(h.storage).all(A, "todo") == []
    assert len(await AgendaStore(h.storage).all(A, "link")) == 1
    assert await _todos(h) == [ref]


async def test_primary_failure_parks_locally(h: Harness) -> None:
    """验收 5 前半：写不进去存本地 pending_push，告诉主人一次，排一分钟后的重试。"""
    h.install()
    todos = FakeTodos()
    h.sources.connect("own_a", "todo", todos, primary=True)
    todos.fail_next(SourceWriteFailed(True))
    result = await _do(h, "agenda.create_todo", {"title": "订票"})
    ref = result.data["id"]
    assert result.ok and ref.startswith("td_")
    assert result.data["item"]["sync"] == "pending_push"
    sent = [n for _, n, _ in h.notifier.sent]
    assert len(sent) == 1
    assert (sent[0].kind, sent[0].proactive, sent[0].ref) == ("result", False, ref)
    timers = await h.scheduler.pending(A, topic="agenda.sync")
    assert [(t.key, t.at) for t in timers] == [(f"agenda.sync:{ref}",
                                                 h.now() + timedelta(seconds=60))]
    assert (await _events(h, "agenda.SyncFailed"))[0]["item_id"] == ref
    assert await todos.list_todos(A) == []


async def test_undo_handles(h: Harness) -> None:
    """验收 7（待办）：句柄 30 天；撤回新建就删、撤回修改回旧值、撤回删除原样回来、撤回完成重开。"""
    h.install()
    made = await _do(h, "agenda.create_todo", {"title": "写周报", "matter_id": "mt_1"})
    assert made.undo is not None and made.undo.expires_at == h.now() + timedelta(days=30)
    ref = made.data["id"]
    edited = await _do(h, "agenda.update_todo", {"todo_id": ref, "title": "写月报",
                                                 "matter_id": None})
    assert edited.data["item"]["title"] == "写月报" and edited.data["item"]["matter_id"] is None
    assert edited.undo is not None
    assert (await h.undo.undo(A, edited.undo.undo_id)).ok
    doc = await AgendaStore(h.storage).get(A, "todo", ref)
    assert doc is not None and (doc.body["title"], doc.body["matter_id"]) == ("写周报", "mt_1")
    done = await _do(h, "agenda.complete_todo", {"todo_id": ref})
    assert done.data["item"]["status"] == "done" and done.undo is not None
    assert (await h.undo.undo(A, done.undo.undo_id)).ok
    before = await AgendaStore(h.storage).get(A, "todo", ref)
    gone = await _do(h, "agenda.delete_todo", {"todo_id": ref})
    assert await _todos(h) == [] and gone.undo is not None
    assert (await h.undo.undo(A, gone.undo.undo_id)).ok
    back = await AgendaStore(h.storage).get(A, "todo", ref)
    assert before is not None and back is not None
    assert (back.body, back.label) == (before.body, before.label)
    assert (await _events(h, "agenda.ItemRestored"))[0] == {"kind": "todo", "item_id": ref}
    assert made.undo is not None and (await h.undo.undo(A, made.undo.undo_id)).ok
    assert await _todos(h) == []


async def test_external_label_cannot_modify(h: Harness) -> None:
    """验收 11：外来内容改不了已有待办（闸门拒、文档不变）；用它新建可以，标签是 external。"""
    h.install()
    ref = (await _do(h, "agenda.create_todo", {"title": "原样"})).data["id"]
    before = await AgendaStore(h.storage).get(A, "todo", ref)
    denied = await _do(h, "agenda.update_todo", {"todo_id": ref, "title": "被改了"},
                       labels=[EXTERNAL_LABEL])
    assert denied.ok is False and denied.decision_id is not None
    after = await AgendaStore(h.storage).get(A, "todo", ref)
    assert before is not None and after is not None and after.version == before.version
    made = await _do(h, "agenda.create_todo", {"title": "邮件里提到的"}, labels=[EXTERNAL_LABEL])
    assert made.ok and made.data["item"]["trust"] == "external"
    assert await AgendaStore(h.storage).label_of(A, made.data["id"]) == EXTERNAL_LABEL


async def test_shared_external_todo_is_read_only(h: Harness) -> None:
    """别人分来的外部待办只读：完成被拒，来源那边没变。"""
    h.install()
    todos = FakeTodos()
    h.sources.connect("own_a", "todo", todos, primary=True)
    shared = todos.seed(A, title="一起做", assigned_to_owner_only=False)
    ref = f"ext:fake.todo:{shared.external_id}"
    result = await _do(h, "agenda.complete_todo", {"todo_id": ref})
    assert result.ok is False and result.data["refused"] == "others"
    assert [t.done for t in await todos.list_todos(A, include_done=True)] == [False]


async def test_external_todo_complete_and_undo(h: Harness) -> None:
    """只派给主人的外部待办：完成写进来源，撤回在来源那边重开；改事项归属记在链接上。"""
    h.install()
    todos = FakeTodos()
    h.sources.connect("own_a", "todo", todos, primary=True)
    mine = todos.seed(A, title="自己的")
    ref = f"ext:fake.todo:{mine.external_id}"
    done = await _do(h, "agenda.complete_todo", {"todo_id": ref})
    assert done.ok and done.data["item"]["status"] == "done" and done.undo is not None
    assert (await h.undo.undo(A, done.undo.undo_id)).ok
    assert [t.done for t in await todos.list_todos(A, include_done=True)] == [False]
    moved = await _do(h, "agenda.update_todo", {"todo_id": ref, "matter_id": "mt_9"})
    assert moved.ok and moved.data["item"]["matter_id"] == "mt_9"


async def test_delete_external_and_restore(h: Harness) -> None:
    """删外部待办在来源那边删；撤回按正本重建一条（新的外部引用），合并视图里只有它。"""
    h.install()
    todos = FakeTodos()
    h.sources.connect("own_a", "todo", todos, primary=True)
    ref = (await _do(h, "agenda.create_todo", {"title": "可删的"})).data["id"]
    gone = await _do(h, "agenda.delete_todo", {"todo_id": ref})
    assert gone.ok and await todos.list_todos(A) == [] and gone.undo is not None
    back = await h.undo.undo(A, gone.undo.undo_id)
    assert back.ok and [t.title for t in await todos.list_todos(A)] == ["可删的"]
    assert await _todos(h) == [back.data["id"]]


async def test_invalid_input_rejected(h: Harness) -> None:
    """不带时区的截止、全是空白的标题：入参就被拒，不调处理函数。"""
    h.install()
    naive = h.now().replace(tzinfo=None)
    assert not (await _do(h, "agenda.create_todo", {"title": "x", "due": naive})).ok
    assert not (await _do(h, "agenda.create_todo", {"title": "   "})).ok
    assert await _todos(h) == []


async def test_external_todo_set_due_then_undo(h: Harness) -> None:
    """外部待办原来没有截止，设了截止再撤回：撤回能办成（截止清不掉，其余回到旧值）。"""
    h.install()
    todos = FakeTodos()
    h.sources.connect("own_a", "todo", todos, primary=True)
    ref = f"ext:fake.todo:{todos.seed(A, title='原名').external_id}"
    edited = await _do(h, "agenda.update_todo", {"todo_id": ref, "title": "新名",
                                                 "due": h.now() + timedelta(days=1)})
    assert edited.ok and edited.undo is not None
    assert (await h.undo.undo(A, edited.undo.undo_id)).ok
    assert [t.title for t in await todos.list_todos(A)] == ["原名"]


async def test_restore_item_rejects_wrong_kind(h: Harness) -> None:
    """恢复时 id 与种类对不上：拒绝，不写一份认不出来的文档。"""
    h.install()
    snapshot = '{"origin": "local", "body": {}, "trust": "owner"}'
    with pytest.raises(AgendaRuleError, match="不是一条 todo"):
        await _do(h, "agenda.restore_item", {"kind": "todo", "item_id": "ext:x:1",
                                             "snapshot": snapshot})
    assert await AgendaStore(h.storage).all(A, "todo") == []
