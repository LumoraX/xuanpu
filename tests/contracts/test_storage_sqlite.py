"""SQLite 版存储跑存储契约，并补 SQLite 特有的用例。"""

from __future__ import annotations

import asyncio
import hashlib
import sqlite3
from typing import TYPE_CHECKING

import pytest

from server.kernel.scope import OWNER_LABEL
from server.kernel.storage.ports import BlobRef, NotFound
from server.kernel.storage.sqlite import SqliteStorage
from server.kernel.storage.sqlite.blobs import blob_path
from tests.contracts.storage_suite import A, B, StorageContract, commit_one_event, put

if TYPE_CHECKING:
    from pathlib import Path

    from server.kernel.storage.ports import Storage


class TestSqlite(StorageContract):
    """``SqliteStorage`` 的契约测试：每条用例在 ``tmp_path`` 下开一个新库。"""

    @pytest.fixture(autouse=True)
    def _tmp(self, tmp_path: Path) -> None:
        """记下本用例的临时目录。"""
        self.tmp = tmp_path

    async def make_storage(self) -> Storage:
        """开一个新库。"""
        return await SqliteStorage.open(self.tmp / "x.db", blob_dir=self.tmp / "blobs")

    async def close_storage(self, storage: Storage) -> None:
        """关库。"""
        await storage.close()  # type: ignore[attr-defined]


async def test_reopen_keeps_data_and_seq(tmp_path: Path) -> None:
    """关库重开：文档与事件还在，下一条事件的 seq 接着上一条。"""
    path, blobs = tmp_path / "x.db", tmp_path / "blobs"
    first = await SqliteStorage.open(path, blob_dir=blobs)
    await put(first, A, "c", "x", {"v": 1})
    await commit_one_event(first, A)
    await first.close()
    second = await SqliteStorage.open(path, blob_dir=blobs)
    try:
        got = await second.documents.get(A, "c", "x")
        assert got is not None
        assert got.body == {"v": 1}
        await commit_one_event(second, A)
        assert [e.seq for e in await second.read_events(A)] == [1, 2]
    finally:
        await second.close()


async def test_mixed_sort_types_checked_beyond_first_page(tmp_path: Path) -> None:
    """排序字段的混合类型在第二页之后才出现，也要在第一页就报 ValueError。"""
    storage = await SqliteStorage.open(tmp_path / "x.db", blob_dir=tmp_path / "b")
    try:
        for n in range(3):
            await put(storage, A, "c", f"d{n}", {"v": n})
        await put(storage, A, "c", "z", {"v": "str"})
        with pytest.raises(ValueError):
            await storage.documents.query(A, "c", order_by="v", limit=1)
    finally:
        await storage.close()


async def test_short_query_like_escapes_wildcards(tmp_path: Path) -> None:
    """不足三个字的词走 LIKE：``%`` 与 ``_`` 按字面，不当通配符。"""
    storage = await SqliteStorage.open(tmp_path / "x.db", blob_dir=tmp_path / "b")
    try:
        await storage.index.upsert(A, "n", "d1", "涨了5%的预算", fields={})
        await storage.index.upsert(A, "n", "d2", "涨了5x的预算", fields={})
        await storage.index.upsert(A, "n", "d3", "a_b", fields={})
        await storage.index.upsert(A, "n", "d4", "axb", fields={})
        assert [h.id for h in await storage.index.search(A, "n", "5%")] == ["d1"]
        assert [h.id for h in await storage.index.search(A, "n", "a_")] == ["d3"]
        assert [h.id for h in await storage.index.search(A, "n", "预算 5%")] == ["d1"]
        with pytest.raises(ValueError):
            await storage.index.search(A, "n", "   ")
    finally:
        await storage.close()


@pytest.mark.parametrize("key", ["../x", "a/../../x", "/etc/passwd", "", "a//b", "./a", "a\\b",
                                 "a\0b"])
def test_blob_path_rejects_bad_keys(tmp_path: Path, key: str) -> None:
    """含 ``..``、绝对路径、空段、反斜杠、NUL 的 key 一律拒绝。"""
    with pytest.raises(ValueError):
        blob_path(tmp_path, "own_a", key)


async def test_blob_files_are_flat_hashed_names(tmp_path: Path) -> None:
    """对象文件平铺在主人目录下，文件名是 key 的 sha256，不随 key 建子目录。"""
    storage = await SqliteStorage.open(tmp_path / "x.db", blob_dir=tmp_path / "blobs")
    try:
        await storage.blobs.put(A, "a/b/c.txt", b"x", content_type="text/plain",
                                label=OWNER_LABEL)
        [path] = [p for p in (tmp_path / "blobs" / "own_a").iterdir()]
        assert path.name == hashlib.sha256(b"a/b/c.txt").hexdigest()
    finally:
        await storage.close()


async def test_cancelled_begin_leaves_no_orphan_transaction(tmp_path: Path) -> None:
    """外部连接占着写锁时，事务的 BEGIN 被取消：之后写连接仍然干净，连续三次写都成功。"""
    path = tmp_path / "x.db"
    storage = await SqliteStorage.open(path, blob_dir=tmp_path / "blobs")
    external = sqlite3.connect(path, isolation_level=None)
    try:
        external.execute("BEGIN IMMEDIATE")

        async def blocked() -> None:
            """会卡在取写锁上的事务。"""
            async with storage.unit_of_work(A):
                pass

        task = asyncio.create_task(blocked())
        await asyncio.sleep(0.3)
        task.cancel()
        with pytest.raises(asyncio.CancelledError):
            await task
        external.execute("ROLLBACK")
        for n in range(3):
            await asyncio.wait_for(put(storage, A, "c", f"d{n}", {"n": n}), 5)
        assert len((await storage.documents.query(A, "c")).items) == 3
    finally:
        external.close()
        await storage.close()


async def test_cancel_during_commit_is_consistent(tmp_path: Path) -> None:
    """提交期间被取消：提交要么完成（回调触发、数据在），要么回滚；之后库仍可写。"""
    storage = await SqliteStorage.open(tmp_path / "x.db", blob_dir=tmp_path / "blobs")
    calls: list[int] = []
    storage.on_commit(lambda owner, seq: calls.append(seq))
    try:
        seen = 0
        for delay in (0, 0.0005, 0.002):
            async def tx() -> None:
                """写文档与事件的事务。"""
                async with storage.unit_of_work(A) as uow:
                    await uow.documents.put(A, "c", f"x{delay}", {}, label=OWNER_LABEL,
                                            expected_version=None)
                    uow.events.append("test.Happened", {}, label=OWNER_LABEL)

            task = asyncio.create_task(tx())
            await asyncio.sleep(delay)
            task.cancel()
            await asyncio.gather(task, return_exceptions=True)
            doc = await storage.documents.get(A, "c", f"x{delay}")
            events = await storage.read_events(A)
            assert (doc is not None) == (len(events) > seen)  # 文档与事件同进同退
            seen = len(events)
            await asyncio.wait_for(put(storage, A, "c", f"after{delay}", {}), 5)
        events = await storage.read_events(A)
        assert [e.seq for e in events] == list(range(1, len(events) + 1))
        assert len(calls) == len(events)
    finally:
        await storage.close()


async def test_blob_rejects_traversal_key_end_to_end(tmp_path: Path) -> None:
    """经存储接口写 ``../`` 的 key 抛 ValueError，目录外不会多出文件；读也一样。"""
    storage = await SqliteStorage.open(tmp_path / "x.db", blob_dir=tmp_path / "blobs")
    try:
        with pytest.raises(ValueError):
            await storage.blobs.put(A, "../evil", b"x", content_type="text/plain",
                                    label=OWNER_LABEL)
        assert not (tmp_path / "blobs" / "evil").exists()
        with pytest.raises(ValueError):
            await storage.blobs.get(A, BlobRef("../x", 1, "text/plain"))
        with pytest.raises(NotFound):
            await storage.blobs.get(B, BlobRef("nope", 1, "text/plain"))
    finally:
        await storage.close()
