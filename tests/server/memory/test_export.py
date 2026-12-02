"""记忆的导出与删除：两个 JSONL 的形状，``erase`` 删干净六个集合与三个检索命名空间。"""

from __future__ import annotations

import json
from typing import Any

from server.contexts.memory.adapters.export import MemoryExportable
from server.contexts.memory.adapters.index import NS_ASSERTION, NS_ENTITY, NS_NOTE
from tests.fakes.export import ZipExportSink, read_package

from ._env import T0, A, B, Env


async def _seed(env: Env) -> dict[str, Any]:
    """A 名下：一个人、一条改过一次的断言、一份笔记；B 名下另一个人。"""
    person = await env.ok("memory.create_entity", {"kind": "person", "name": "张三",
                                                   "aliases": "老张"})
    asr = await env.ok("memory.record", {"subject": person.data["id"], "predicate": "title",
                                         "value": "总监"})
    await env.ok("memory.correct", {"assertion_id": asr.data["id"], "new_value": "副总裁"})
    fid = await env.file("西溪园区的仓库", name="n.md", content_type="text/markdown")
    await env.ok("memory.import_notes", {"file_id": fid})
    await env.ok("memory.create_entity", {"kind": "person", "name": "李四"}, B)
    return {"person": person.data["id"], "assertion": asr.data["id"]}


def _jsonl(data: bytes) -> list[dict[str, Any]]:
    """读回一个 JSONL。"""
    return [json.loads(line) for line in data.decode().splitlines()]


async def test_export_writes_entities_and_assertions_with_revisions() -> None:
    """导出 memory/entities 与 memory/assertions；断言连同全部修订；只有本主人的。"""
    env = Env()
    ids = await _seed(env)
    sink = ZipExportSink(owner_id="own_a", exported_at=T0)
    await MemoryExportable(storage=lambda: env.st).export(A, sink)
    package = read_package(sink.finish())
    entities = _jsonl(package["memory/entities.jsonl"])
    assert [(e["id"], e["name"], e["aliases"]) for e in entities] == [
        (ids["person"], "张三", ["老张"])]
    assert entities[0]["label"]["trust"] == "owner"
    [row] = _jsonl(package["memory/assertions.jsonl"])
    assert row["id"] == ids["assertion"] and row["state"] == "active"
    assert [r["value"] for r in row["revisions"]] == ["总监", "副总裁"]
    assert row["current_revision_id"] == row["revisions"][-1]["id"]
    first = row["revisions"][0]
    assert {"subject_id", "predicate", "provenance", "source_kind", "source_ref",
            "recorded_at", "label"} <= set(first)
    assert "undo_ids" not in row and "undo_ids" not in entities[0]
    [note] = _jsonl(package["memory/notes.jsonl"])
    assert note["text"] == "西溪园区的仓库" and note["name"] == "n.md"
    [batch] = _jsonl(package["memory/imports.jsonl"])
    assert batch["kind"] == "notes" and batch["note_ids"] == [note["id"]]
    assert "undo_ids" not in batch


async def test_erase_removes_everything_of_this_owner_only() -> None:
    """erase 后 A 的六个集合与三个命名空间都空了；B 不受影响；可以重跑。"""
    env = Env()
    await _seed(env)
    exportable = MemoryExportable(storage=lambda: env.st)
    assert set(await env.collections()) >= {"memory.entity", "memory.assertion",
                                             "memory.assertion_revision", "memory.note",
                                             "memory.import_batch", "memory.quota"}
    await exportable.erase(A)
    assert await env.collections() == {}
    for namespace, q in ((NS_ENTITY, "张三"), (NS_ASSERTION, "副总裁"), (NS_NOTE, "西溪园区")):
        assert await env.st.index.search(A, namespace, q) == []
    assert [e.name for e in await env.mem.entities(B)] == ["李四"]
    await exportable.erase(A)
