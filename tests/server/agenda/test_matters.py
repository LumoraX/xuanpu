"""事项与承诺：承诺到点（验收 10）、关闭后不再到点、事项的建改归档与撤回。"""

from __future__ import annotations

from datetime import timedelta
from typing import TYPE_CHECKING, Any

from server.contexts.agenda.application.store import AgendaStore
from tests.fakes.scope import scope_for

if TYPE_CHECKING:
    from server.kernel.commands import CommandResult
    from tests.server.agenda.harness import Harness

A = scope_for("own_a")
DAY = 86400.0


async def _do(h: Harness, name: str, payload: dict[str, Any]) -> CommandResult:
    """以主人 A 的身份派发。"""
    return await h.bus.dispatch(A, name, payload)


async def _due(h: Harness) -> list[tuple[str, str]]:
    """事件日志里的 ``CommitmentDue``：（承诺，阶段）。"""
    return [(e.payload["commitment_id"], e.payload["phase"])
            for e in await h.storage.read(A, types=["agenda.CommitmentDue"])]


async def test_commitment_due_twice_then_closed(h: Harness) -> None:
    """主人答应别人的、三天后到期：到期前 24 小时一次、到期时一次。"""
    h.install()
    made = await _do(h, "agenda.record_commitment", {
        "title": "周五前回老王电话", "due_at": h.now() + timedelta(days=3),
        "counterparty": "老王"})
    cid = made.data["id"]
    assert made.data["item"]["direction"] == "owner_promised"
    assert made.data["item"]["counterpart"] == "老王"
    await h.tick(2 * DAY)
    assert await _due(h) == [(cid, "before")]
    await h.tick(DAY)
    assert await _due(h) == [(cid, "before"), (cid, "due")]


async def test_closed_commitment_never_due(h: Harness) -> None:
    """记下后马上关闭：之后不再到点。"""
    h.install()
    cid = (await _do(h, "agenda.record_commitment", {
        "title": "交方案", "due_at": h.now() + timedelta(days=3)})).data["id"]
    closed = await _do(h, "agenda.close_commitment", {"commitment_id": cid, "outcome": "kept"})
    assert closed.ok and closed.data["item"]["status"] == "kept"
    await h.tick(4 * DAY)
    assert await _due(h) == []
    assert await h.scheduler.pending(A, topic="agenda.commitment") == []


async def test_promised_to_owner_due_once_and_undo_close(h: Harness) -> None:
    """别人答应主人的只在到期时一次；撤回关闭后重新排上。"""
    h.install()
    cid = (await _do(h, "agenda.record_commitment", {
        "title": "老张给报价", "due_at": h.now() + timedelta(days=2),
        "direction": "promised_to_owner"})).data["id"]
    closed = await _do(h, "agenda.close_commitment", {"commitment_id": cid,
                                                      "outcome": "dropped"})
    assert closed.undo is not None and (await h.undo.undo(A, closed.undo.undo_id)).ok
    await h.tick(2 * DAY)
    assert await _due(h) == [(cid, "due")]


async def test_commitment_delete_and_restore(h: Harness) -> None:
    """删掉承诺取消到点；撤回删除恢复原样。"""
    h.install()
    made = await _do(h, "agenda.record_commitment", {
        "title": "寄合同", "due_at": h.now() + timedelta(days=1)})
    cid = made.data["id"]
    gone = await _do(h, "agenda.delete_commitment", {"commitment_id": cid})
    assert await h.scheduler.pending(A, topic="agenda.commitment") == []
    assert gone.undo is not None and (await h.undo.undo(A, gone.undo.undo_id)).ok
    doc = await AgendaStore(h.storage).get(A, "commitment", cid)
    assert doc is not None and doc.body["what"] == "寄合同"
    assert len(await h.scheduler.pending(A, topic="agenda.commitment")) == 1


async def test_matter_lifecycle_and_undo(h: Harness) -> None:
    """事项：建、改、归档，各自撤回都回到原样。"""
    h.install()
    made = await _do(h, "agenda.create_matter", {"title": "装修"})
    mid = made.data["id"]
    edited = await _do(h, "agenda.update_matter", {"matter_id": mid, "title": "装修新家",
                                                   "description": "预算 20 万"})
    assert edited.undo is not None and (await h.undo.undo(A, edited.undo.undo_id)).ok
    doc = await AgendaStore(h.storage).get(A, "matter", mid)
    assert doc is not None and (doc.body["title"], doc.body["description"]) == ("装修", "")
    archived = await _do(h, "agenda.archive_matter", {"matter_id": mid})
    assert archived.data["item"]["status"] == "archived" and archived.undo is not None
    assert (await h.undo.undo(A, archived.undo.undo_id)).ok
    doc = await AgendaStore(h.storage).get(A, "matter", mid)
    assert doc is not None and doc.body["status"] == "active"
    assert made.undo is not None and (await h.undo.undo(A, made.undo.undo_id)).ok
    doc = await AgendaStore(h.storage).get(A, "matter", mid)
    assert doc is not None and doc.body["status"] == "archived"
    changes = [e.payload["change"] for e in await h.storage.read(
        A, types=["agenda.MatterChanged"])]
    assert changes[0] == "created" and "archived" in changes


async def test_matter_delete_and_restore_undo(h: Harness) -> None:
    """删除事项后从存储移除并发 deleted 事件；30 天内撤回可按快照完整恢复。"""
    h.install()
    made = await _do(h, "agenda.create_matter", {"title": "壁仞项目", "description": "第一阶段"})
    mid = made.data["id"]
    deleted = await _do(h, "agenda.delete_matter", {"matter_id": mid})
    assert deleted.ok and deleted.data["deleted"] is True and deleted.undo is not None
    assert await AgendaStore(h.storage).get(A, "matter", mid) is None

    restored = await h.undo.undo(A, deleted.undo.undo_id)
    assert restored.ok
    doc = await AgendaStore(h.storage).get(A, "matter", mid)
    assert doc is not None
    assert (doc.body["title"], doc.body["description"], doc.body["status"]) == (
        "壁仞项目", "第一阶段", "active")
    changes = [e.payload["change"] for e in await h.storage.read(
        A, types=["agenda.MatterChanged"])]
    assert "deleted" in changes and "restored" in changes
