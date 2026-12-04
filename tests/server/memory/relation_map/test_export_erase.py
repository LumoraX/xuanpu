"""导出与注销（N5 设计稿 6.1 第 14 条）。"""

from __future__ import annotations

import json
from typing import Any

from server.contexts.memory.adapters.export import MemoryExportable
from server.contexts.memory.adapters.map_docs import MAP_COLLECTIONS
from server.contexts.memory.adapters.vector_export import VectorExportable
from tests.fakes.export import ZipExportSink, read_package
from tests.server.memory.relation_map._rig import T0, A, B, VectorRig


def _jsonl(data: bytes) -> list[dict[str, Any]]:
    """读回一个 JSONL。"""
    return [json.loads(line) for line in data.decode().splitlines()]


async def _seed(r: VectorRig) -> dict[str, str]:
    """主人连的边、推演边（一条断开过）、一处矛盾、建好的向量。"""
    wang = await r.entity_id_or_new("王总")
    zhou = await r.entity_id_or_new("老周")
    linked = await r.say(zhou, "rel.friend", wang)
    await r.say("陈姐", "履历", "和王总共事过")
    await r.say("老张", "works_at", "华辰")
    zhang = await r.entity_id("老张")
    await r.say(zhang, "works_at", "宁远")
    await r.settle()
    return {"linked": linked.id, "zhou": zhou}


async def test_export_has_owner_edges_and_contradictions() -> None:
    """导出包里有关系与矛盾两份文件：主人连的边在、推演边不在；向量不导出。"""
    r = VectorRig()
    ids = await _seed(r)
    sink = ZipExportSink(owner_id="own_a", exported_at=T0)
    await MemoryExportable(storage=lambda: r.st, relation_map=True).export(A, sink)
    await VectorExportable(lambda: r.index).export(A, sink)
    package = read_package(sink.finish())
    relations = _jsonl(package["memory/relations.jsonl"])
    assert all(e["by"] in ("owner", "butler") for e in relations)
    (friend,) = [e for e in relations if e["predicate"] == "rel.friend"]
    assert (friend["subject_id"], friend["assertion_ids"]) == (ids["zhou"], [ids["linked"]])
    assert {e["predicate"] for e in relations} == {"rel.friend", "works_at"}
    (ctr,) = _jsonl(package["memory/contradictions.jsonl"])
    assert ctr["state"] == "open" and ctr["predicate"] == "works_at"
    assert not any("vector" in name for name in package)


async def test_export_off_has_no_new_files() -> None:
    """段关着：导出包与第一版相同，没有两份新文件。"""
    r = VectorRig()
    await _seed(r)
    sink = ZipExportSink(owner_id="own_a", exported_at=T0)
    await MemoryExportable(storage=lambda: r.st).export(A, sink)
    package = read_package(sink.finish())
    assert "memory/relations.jsonl" not in package
    assert "memory/contradictions.jsonl" not in package


async def test_erase_clears_everything_for_owner_only() -> None:
    """注销：四个集合与向量里这位主人 0 行；别的主人不动。"""
    r = VectorRig()
    await _seed(r)
    await r.say("小B", "note.备注", "B 的事", scope=B)
    await MemoryExportable(storage=lambda: r.st).erase(A)
    await VectorExportable(lambda: r.index).erase(A)
    for collection in MAP_COLLECTIONS:
        assert await r.docs(collection) == [], collection
    assert await r.index.index_entries(A) == []
    assert await r.docs("memory.vector_mark", B)
