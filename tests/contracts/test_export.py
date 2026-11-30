"""导出与注销的契约测试（规范第 7.5 节）：``DocumentExportable`` 在三份存储上都跑。

导出包格式：``manifest.json`` + ``events.jsonl`` + ``<name>/*.jsonl`` + ``files/``。注销只删这位主人的
文档、事件、索引与对象，别的主人不受影响。Postgres 没有可用的库时跳过。
"""

from __future__ import annotations

import io
import json
import zipfile
from datetime import UTC, datetime
from typing import TYPE_CHECKING, Any

import pytest

from server.kernel.export import DocumentExportable, ImportReport, LegacyLink
from server.kernel.scope import OWNER_LABEL, OwnerId
from server.kernel.storage.memory import MemoryStorage
from server.kernel.storage.ports import BlobRef, NotFound
from server.kernel.storage.sqlite import SqliteStorage
from tests.contracts.storage_suite import A, B
from tests.contracts.test_storage_postgres import pg_storage
from tests.fakes import events as _registered_test_events  # noqa: F401 —— 导入即登记测试事件
from tests.fakes.export import ZipExportSink, read_package

if TYPE_CHECKING:
    from collections.abc import AsyncIterator
    from pathlib import Path

    from server.kernel.scope import Scope

EXPORTED_AT = datetime(2026, 12, 1, 9, tzinfo=UTC)


@pytest.fixture(params=["memory", "sqlite", "postgres"])
async def storage(request: pytest.FixtureRequest, tmp_path: Path) -> AsyncIterator[Any]:
    """三份存储各跑一遍；Postgres 没有库时跳过。"""
    if request.param == "memory":
        yield MemoryStorage()
        return
    if request.param == "sqlite":
        sqlite = await SqliteStorage.open(tmp_path / "x.db", blob_dir=tmp_path / "blobs")
        try:
            yield sqlite
        finally:
            await sqlite.close()
        return
    dsn = request.getfixturevalue("postgres_dsn")
    async with pg_storage(dsn, tmp_path / "blobs") as (postgres, _env):
        yield postgres


async def _fill(storage: Any, scope: Scope, tag: str) -> None:
    """给一位主人写两种集合的文档、两条事件、一条索引、一个对象。"""
    async with storage.unit_of_work(scope) as uow:
        await uow.documents.put(scope, "agenda.todo", "t1", {"title": f"{tag} 交房租", "n": 1},
                                label=OWNER_LABEL, expected_version=None)
        await uow.documents.put(scope, "agenda.todo", "t2", {"title": f"{tag} 买菜"},
                                label=OWNER_LABEL, expected_version=None)
        await uow.documents.put(scope, "memory.note", "n1", {"text": "喜欢喝茶"},
                                label=OWNER_LABEL, expected_version=None)
        uow.events.append("test.Happened", {"k": 1}, label=OWNER_LABEL)
        uow.events.append("test.Linked", {"todo_id": "t1"}, label=OWNER_LABEL,
                          commission_id="cm_1")
    await storage.index.upsert(scope, "notes", "n1", f"{tag} 喜欢喝茶", fields={"kind": "note"})
    await storage.blobs.put(scope, "photo.png", f"{tag}-bytes".encode(),
                            content_type="image/png", label=OWNER_LABEL)


def _exporter(storage: Any) -> DocumentExportable:
    """存储同时满足 Storage、EventReader 与 OwnerInventory。"""
    return DocumentExportable(storage, events=storage, inventory=storage)


async def test_document_exportable_roundtrip_and_erase(storage: Any, tmp_path: Path) -> None:
    """导出包有 manifest 与 events.jsonl；注销后 A 什么都不剩，B 原样。"""
    await _fill(storage, A, "A")
    await _fill(storage, B, "B")
    exporter = _exporter(storage)
    sink = ZipExportSink(owner_id=A.owner_id, exported_at=EXPORTED_AT)
    await exporter.export(A, sink)
    package = read_package(sink.finish())

    manifest = json.loads(package["manifest.json"])
    assert manifest["owner_id"] == "own_a"
    assert {e["path"] for e in manifest["entries"]} == set(package) - {"manifest.json"}
    events = [json.loads(line) for line in package["events.jsonl"].splitlines()]
    assert [(e["seq"], e["type"]) for e in events] == [(1, "test.Happened"), (2, "test.Linked")]
    assert events[1]["commission_id"] == "cm_1" and events[1]["payload"] == {"todo_id": "t1"}
    todos = [json.loads(line) for line in package["documents/agenda.todo.jsonl"].splitlines()]
    assert [(t["id"], t["body"]["title"]) for t in todos] == [("t1", "A 交房租"), ("t2", "A 买菜")]
    assert todos[0]["label"]["trust"] == "owner"
    assert "documents/memory.note.jsonl" in package
    blobs = [json.loads(line) for line in package["documents/_blobs.jsonl"].splitlines()]
    assert [(b["key"], b["content_type"]) for b in blobs] == [("photo.png", "image/png")]
    assert package[blobs[0]["file"]] == b"A-bytes"

    await exporter.erase(A)
    assert await storage.collections(A) == []
    assert (await storage.documents.query(A, "agenda.todo")).items == []
    assert await storage.read(A) == []
    assert await storage.index_entries(A) == []
    assert await storage.index.search(A, "notes", "喝茶") == []
    with pytest.raises(NotFound):
        await storage.blobs.get(A, BlobRef("photo.png", 7, "image/png"))
    assert [o async for o in storage.owners()] == [OwnerId("own_b")]
    owner_dir = tmp_path / "blobs" / "own_a"
    assert not owner_dir.exists() or not any(owner_dir.iterdir())

    assert [d.id for d in (await storage.documents.query(B, "agenda.todo")).items] == ["t1", "t2"]
    assert len(await storage.read(B)) == 2
    assert [h.id for h in await storage.index.search(B, "notes", "喝茶")] == ["n1"]
    assert await storage.blobs.get(B, BlobRef("photo.png", 7, "image/png")) == b"B-bytes"


async def test_erase_is_repeatable_and_seq_restarts(storage: Any) -> None:
    """注销可以重跑；注销之后再写，事件序号从 1 重新起。"""
    await _fill(storage, A, "A")
    exporter = _exporter(storage)
    await exporter.erase(A)
    await exporter.erase(A)
    async with storage.unit_of_work(A) as uow:
        uow.events.append("test.Happened", {}, label=OWNER_LABEL)
    assert [e.seq for e in await storage.read(A)] == [1]


async def test_inventory_lists_owner_data(storage: Any) -> None:
    """清单只列这位主人的集合、索引条目与对象。"""
    await _fill(storage, A, "A")
    assert await storage.collections(A) == ["agenda.todo", "memory.note"]
    assert await storage.index_entries(A) == [("notes", "n1")]
    stored = await storage.stored_blobs(A)
    assert [(s.ref.key, s.ref.size, s.label.trust) for s in stored] == [("photo.png", 7, "owner")]
    assert await storage.collections(B) == []


def test_zip_sink_rejects_bad_paths_and_duplicates() -> None:
    """导出包里的路径不能越界、不能重名；收尾之后不能再写。"""
    sink = ZipExportSink(owner_id="own_a", exported_at=EXPORTED_AT)
    sink.write_jsonl("events", [{"seq": 1}])
    for bad in ("../x", "/abs", "a//b", ""):
        with pytest.raises(ValueError):
            sink.write_jsonl(bad, [])
        with pytest.raises(ValueError):
            sink.write_file(bad, b"")
    with pytest.raises(ValueError, match="已写过"):
        sink.write_jsonl("events", [])
    package = read_package(sink.finish())
    assert package["events.jsonl"] == b'{"seq": 1}\n'
    with pytest.raises(RuntimeError):
        sink.write_file("x", b"1")


def test_legacy_value_types() -> None:
    """旧数据导入的值类型：冻结、字段齐。"""
    link = LegacyLink(owner_id=OwnerId("own_a"), tenant_id="t-1", user_id="u-1")
    report = ImportReport(imported=3, skipped=1, notes=("两条没有标题",))
    assert (link.tenant_id, report.imported, report.notes) == ("t-1", 3, ("两条没有标题",))
    with pytest.raises(AttributeError):
        link.tenant_id = "t-2"  # type: ignore[misc]
    assert zipfile.is_zipfile(io.BytesIO(ZipExportSink(owner_id="own_a",
                                                       exported_at=EXPORTED_AT).finish()))
