"""事务的存储助手、事件类型与端口包。"""

from __future__ import annotations

from datetime import UTC, datetime
from typing import TYPE_CHECKING

import pytest
from pydantic import ValidationError

from server.contexts.agenda import events as agenda_events
from server.contexts.agenda.application.ports import AgendaPorts
from server.contexts.agenda.application.store import (
    COLLECTIONS,
    ITEM_KINDS,
    AgendaStore,
    Delete,
    Emit,
    Put,
    commit,
)
from server.contexts.agenda.domain.records import LinkRecord, TodoRecord, new_id
from server.kernel.events.registry import registered
from server.kernel.scope import EXTERNAL_LABEL, OWNER_LABEL
from tests.fakes.scope import scope_for

if TYPE_CHECKING:
    from tests.server.agenda.harness import Harness

A = scope_for("own_a")
B = scope_for("own_b")


def _todo(id: str, title: str = "买牛奶") -> TodoRecord:
    """造一条本地待办记录。"""
    return TodoRecord(id=id, title=title, description="", status="open",
                      due_at=datetime(2026, 12, 2, 1, 0, tzinfo=UTC), matter_id=None,
                      source="owner", sync="local", target_source=None, attempts=0,
                      last_error_code=None)


def _created(todo_id: str) -> dict[str, object]:
    """一份合模型的 ``agenda.TodoCreated`` payload。"""
    return {"todo_id": todo_id, "title": "买牛奶", "due_at": None, "source_id": None}


async def test_commit_writes_docs_and_events_atomically(h: Harness) -> None:
    """合规时文档与事件一起落；事件 payload 不合模型时整个事务回滚、文档不在。"""
    store = AgendaStore(h.storage)
    good = new_id("td")
    await commit(h.storage, A, puts=[Put("todo", good, _todo(good).to_body(), OWNER_LABEL, None)],
                 emits=[Emit("agenda.TodoCreated", _created(good), OWNER_LABEL)])
    doc = await store.get(A, "todo", good)
    assert doc is not None and doc.collection == "agenda.todo"
    logged = await h.storage.read(A, types={"agenda.TodoCreated"})
    assert [e.payload["todo_id"] for e in logged] == [good]

    bad = new_id("td")
    with pytest.raises(ValidationError):
        await commit(h.storage, A,
                     puts=[Put("todo", bad, _todo(bad).to_body(), OWNER_LABEL, None)],
                     deletes=[Delete("todo", good, doc.version)],
                     emits=[Emit("agenda.TodoCreated", {**_created(bad), "bogus": 1},
                                 OWNER_LABEL)])
    assert await store.get(A, "todo", bad) is None
    assert await store.get(A, "todo", good) is not None
    assert len(await h.storage.read(A, types={"agenda.TodoCreated"})) == 1


async def test_commit_deletes(h: Harness) -> None:
    """``Delete`` 按版本真删；``Emit`` 的 payload 也可以直接给事件模型。"""
    store = AgendaStore(h.storage)
    tid = new_id("td")
    await commit(h.storage, A, puts=[Put("todo", tid, _todo(tid).to_body(), OWNER_LABEL, None)])
    doc = await store.get(A, "todo", tid)
    assert doc is not None
    deleted = agenda_events.TodoDeleted(todo_id=tid, title="买牛奶", due_at=None,
                                        source_id=None)
    await commit(h.storage, A, deletes=[Delete("todo", tid, doc.version)],
                 emits=[Emit("agenda.TodoDeleted", deleted, OWNER_LABEL)])
    assert await store.get(A, "todo", tid) is None
    logged = await h.storage.read(A, types={"agenda.TodoDeleted"})
    assert [e.payload for e in logged] == [deleted.model_dump(mode="json")]


async def test_label_of_by_prefix(h: Harness) -> None:
    """``td_…`` 查待办集合，``ext:`` 查链接集合，各自读回标签；别的主人读回 None。"""
    store = AgendaStore(h.storage)
    tid = new_id("td")
    ref = "ext:fake.todo:1"
    link = LinkRecord(id=ref, kind="todo", source_id="fake.todo", external_id="1",
                      matter_id=None, hold_for=None, local_id=tid, description="",
                      timezone=None)
    await commit(h.storage, A, puts=[
        Put("todo", tid, _todo(tid).to_body(), OWNER_LABEL, None),
        Put("link", ref, link.to_body(), EXTERNAL_LABEL, None),
    ])
    assert await store.label_of(A, tid) == OWNER_LABEL
    assert await store.label_of(A, ref) == EXTERNAL_LABEL
    assert await store.label_of(B, tid) is None
    assert await store.label_of(B, ref) is None
    assert await store.label_of(A, new_id("ev")) is None
    with pytest.raises(ValueError, match="前缀"):
        await store.label_of(A, "zz_1")

    found = await store.link_for_local(A, tid)
    assert found is not None and found.id == ref
    assert await store.link_for_local(B, tid) is None
    assert await store.link_for_local(A, new_id("td")) is None


async def test_all_pages_through(h: Harness) -> None:
    """存 250 条，``all`` 翻完全部页返回 250 条；带条件与排序也照常。"""
    store = AgendaStore(h.storage)
    ids = [new_id("td") for _ in range(250)]
    await commit(h.storage, A, puts=[
        Put("todo", tid, _todo(tid, title=f"第 {n} 件").to_body(), OWNER_LABEL, None)
        for n, tid in enumerate(ids)
    ])
    docs = await store.all(A, "todo")
    assert len(docs) == 250
    assert {d.id for d in docs} == set(ids)
    ordered = await store.all(A, "todo", where={"status": "open"}, order_by="-title")
    assert len(ordered) == 250
    assert [d.body["title"] for d in ordered] == sorted(
        (d.body["title"] for d in docs), reverse=True)
    assert await store.all(B, "todo") == []


async def test_event_payload_forbids_extra() -> None:
    """每个事件模型都已登记且 ``extra="forbid"``；多出字段、标题超 80 字都不合模型。"""
    names = agenda_events.EVENT_TYPES
    assert len(names) == 23
    for name, model in names.items():
        assert name.startswith("agenda.")
        assert registered(name) is model
        assert model.model_config.get("extra") == "forbid"
    with pytest.raises(ValidationError):
        agenda_events.TodoCreated.model_validate({**_created("td_1"), "note": "x"})
    with pytest.raises(ValidationError):
        agenda_events.TodoCreated.model_validate({**_created("td_1"), "title": "长" * 81})
    with pytest.raises(ValidationError):
        agenda_events.ConflictRef.model_validate(
            {"kind": "tight", "first_ref": "a", "second_ref": "b", "gap_minutes": 3, "x": 1})
    assert agenda_events.summary_of("长" * 200) == "长" * 79 + "…"
    assert agenda_events.summary_of("短标题") == "短标题"


def test_collections_and_kinds() -> None:
    """集合名与 kind 一一对应；``ITEM_KINDS`` 不含链接。"""
    assert COLLECTIONS["todo"] == "agenda.todo"
    assert COLLECTIONS["link"] == "agenda.link"
    assert len(set(COLLECTIONS.values())) == 7
    assert "link" not in ITEM_KINDS
    assert set(ITEM_KINDS) == set(COLLECTIONS) - {"link"}


async def test_harness_ports(h: Harness) -> None:
    """端口包里的时钟跟着假时钟走，配置段是默认值。"""
    ports = h.ports()
    assert isinstance(ports, AgendaPorts)
    assert ports.clock() == h.clock.now
    await h.clock.advance(60)
    assert ports.clock() == h.clock.now
    assert ports.settings.tight_gap_minutes == 30
    await h.settle()
