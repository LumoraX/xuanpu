"""SQLite 版存储跑存储契约，并补 SQLite 特有的用例。"""

from __future__ import annotations

import asyncio
import sqlite3
from typing import TYPE_CHECKING

import pytest

from server.kernel.scope import OWNER_LABEL
from server.kernel.storage.ports import BlobRef, NotFound
from server.kernel.storage.sqlite import SqliteStorage
from server.kernel.storage.sqlite.blobs import check_key
from tests.contracts.storage_suite import A, B, StorageContract, commit_one_event, put

if TYPE_CHECKING:
    from collections.abc import Awaitable, Callable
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
        check_key("own_a", key)


async def test_blob_files_are_flat_and_metadata_is_the_truth(tmp_path: Path) -> None:
    """对象文件平铺在主人目录下；没有元数据行时，目录里有同名文件也读不到；覆盖后旧文件被清掉。"""
    storage = await SqliteStorage.open(tmp_path / "x.db", blob_dir=tmp_path / "blobs")
    try:
        ref = await storage.blobs.put(A, "a/b/c.txt", b"x", content_type="text/plain",
                                      label=OWNER_LABEL)
        owner_dir = tmp_path / "blobs" / "own_a"
        [first] = list(owner_dir.iterdir())
        assert first.is_file()
        await storage.blobs.put(A, "a/b/c.txt", b"y", content_type="text/plain",
                                label=OWNER_LABEL)
        [second] = list(owner_dir.iterdir())
        assert second != first
        await storage.blobs.delete(A, ref)
        assert list(owner_dir.iterdir()) == []
        orphan = owner_dir / "orphan"
        orphan.write_bytes(b"leftover")
        with pytest.raises(NotFound):
            await storage.blobs.get(A, BlobRef("orphan", 8, "text/plain"))
    finally:
        await storage.close()


async def test_rolled_back_blob_ops_leave_no_stray_files(tmp_path: Path) -> None:
    """回滚的事务里存、覆盖、删对象：磁盘上只剩原来的那个文件。"""
    storage = await SqliteStorage.open(tmp_path / "x.db", blob_dir=tmp_path / "blobs")
    try:
        await storage.blobs.put(A, "k", b"orig", content_type="text/plain", label=OWNER_LABEL)
        owner_dir = tmp_path / "blobs" / "own_a"
        before = sorted(p.name for p in owner_dir.iterdir())
        with pytest.raises(RuntimeError):
            async with storage.unit_of_work(A):
                await storage.blobs.put(A, "k", b"new", content_type="text/plain",
                                        label=OWNER_LABEL)
                await storage.blobs.put(A, "n", b"new", content_type="text/plain",
                                        label=OWNER_LABEL)
                await storage.blobs.delete(A, BlobRef("k", 3, "text/plain"))
                raise RuntimeError("boom")
        assert sorted(p.name for p in owner_dir.iterdir()) == before
        assert await storage.blobs.get(A, BlobRef("k", 4, "text/plain")) == b"orig"
    finally:
        await storage.close()


async def test_unrelated_task_waits_for_the_lock_then_applies(tmp_path: Path) -> None:
    """事务外另起的任务写索引不并入事务：它排队等锁，事务回滚后它的写照常生效。"""
    storage = await SqliteStorage.open(tmp_path / "x.db", blob_dir=tmp_path / "blobs")
    try:
        started = asyncio.Event()

        async def outsider() -> None:
            """事务开着时写索引。"""
            await started.wait()
            await storage.index.upsert(A, "memory", "o1", "局外人写的", fields={})

        task = asyncio.create_task(outsider())
        with pytest.raises(RuntimeError):
            async with storage.unit_of_work(A):
                started.set()
                await asyncio.sleep(0.2)
                assert not task.done()  # 在等写锁，没有并入事务
                raise RuntimeError("boom")
        await asyncio.wait_for(task, 5)
        assert [h.id for h in await storage.index.search(A, "memory", "局外人")] == ["o1"]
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


async def test_cancel_during_commit_still_commits(tmp_path: Path) -> None:
    """COMMIT 进行中被取消：提交照样完成（文档、事件在，回调触发），取消随后才抛出。"""
    storage = await SqliteStorage.open(tmp_path / "x.db", blob_dir=tmp_path / "blobs")
    calls: list[int] = []
    storage.on_commit(lambda owner, seq: calls.append(seq))
    writer = storage._db.writer  # noqa: SLF001 —— 测试要拦下提交这一步
    real_execute = writer.execute
    in_commit = asyncio.Event()

    async def slow_execute(sql: str, *args: object) -> object:
        """遇到 COMMIT 先停一会儿，让取消落在提交中间。"""
        if sql == "COMMIT":
            in_commit.set()
            await asyncio.sleep(0.2)
        return await real_execute(sql, *args)  # type: ignore[arg-type]

    writer.execute = slow_execute  # type: ignore[method-assign,assignment]

    async def tx() -> None:
        """写文档与事件的事务。"""
        async with storage.unit_of_work(A) as uow:
            await uow.documents.put(A, "c", "x", {}, label=OWNER_LABEL, expected_version=None)
            uow.events.append("test.Happened", {}, label=OWNER_LABEL)

    try:
        task = asyncio.create_task(tx())
        await asyncio.wait_for(in_commit.wait(), 5)
        task.cancel()
        with pytest.raises(asyncio.CancelledError):
            await task
        assert await storage.documents.get(A, "c", "x") is not None
        assert [e.seq for e in await storage.read_events(A)] == [1]
        assert calls == [1]
        writer.execute = real_execute  # type: ignore[method-assign]
        await asyncio.wait_for(put(storage, A, "c", "after", {}), 5)  # 锁已释放、库仍可写
    finally:
        writer.execute = real_execute  # type: ignore[method-assign]
        await storage.close()


async def test_child_write_straddling_parent_commit_is_rejected(tmp_path: Path) -> None:
    """子任务的对象写跨过父事务的提交：抛 RuntimeError，不落进别人的事务，不留被引用的孤儿。"""
    storage = await SqliteStorage.open(tmp_path / "x.db", blob_dir=tmp_path / "blobs")
    writer = storage._db.writer  # noqa: SLF001 —— 测试要把子任务停在两条语句之间
    real_execute = writer.execute
    after_select, gate = asyncio.Event(), asyncio.Event()

    async def gated_execute(sql: str, *args: object) -> object:
        """子任务查完旧元数据后停住，等测试放行。"""
        result = await real_execute(sql, *args)  # type: ignore[arg-type]
        if sql.startswith("SELECT file FROM xp_blobs"):
            after_select.set()
            await gate.wait()
        return result

    async def child() -> None:
        """未被等待的子任务：存一个对象。"""
        await storage.blobs.put(A, "k", b"late", content_type="text/plain", label=OWNER_LABEL)

    try:
        writer.execute = gated_execute  # type: ignore[method-assign,assignment]
        async with storage.unit_of_work(A):
            task = asyncio.create_task(child())
            await asyncio.wait_for(after_select.wait(), 5)
        with pytest.raises(RuntimeError, match="事务已结束"):
            async with storage.unit_of_work(B) as uow_b:
                await uow_b.documents.put(B, "c", "x", {}, label=OWNER_LABEL,
                                          expected_version=None)
                gate.set()
                await asyncio.wait_for(task, 5)
        writer.execute = real_execute  # type: ignore[method-assign]
        assert await storage.documents.get(B, "c", "x") is None  # B 的事务没被牵连，已回滚
        with pytest.raises(NotFound):
            await storage.blobs.get(A, BlobRef("k", 4, "text/plain"))
        cur = await storage._db.reader.execute("SELECT COUNT(*) FROM xp_blobs")  # noqa: SLF001
        assert (await cur.fetchone()) == (0,)
        assert list((tmp_path / "blobs" / "own_a").iterdir()) == []  # 孤儿文件已清
    finally:
        writer.execute = real_execute  # type: ignore[method-assign]
        await storage.close()


async def _blob_rows_and_files(storage: SqliteStorage, owner_dir: Path) -> tuple[set[str],
                                                                                 set[str]]:
    """xp_blobs 里各行指向的文件名，与主人目录里实际存在的文件名。"""
    cur = await storage._db.reader.execute("SELECT file FROM xp_blobs")  # noqa: SLF001
    rows = {r[0] for r in await cur.fetchall()}
    files = {p.name for p in owner_dir.iterdir()} if owner_dir.exists() else set()
    return rows, files


async def test_cancelled_blob_write_in_joined_unit_of_work_keeps_rows_and_files_aligned(
        tmp_path: Path) -> None:
    """事务里的对象写在语句已执行后被取消、调用方吞掉取消、事务照常提交：已提交的行都指向存在的
    文件，也不留无人引用的文件（覆盖与删除各走一遍）。"""
    storage = await SqliteStorage.open(tmp_path / "x.db", blob_dir=tmp_path / "blobs")
    owner_dir = tmp_path / "blobs" / "own_a"
    writer = storage._db.writer  # noqa: SLF001 —— 测试要把取消落在语句执行之后
    real_execute = writer.execute
    executed, gate = asyncio.Event(), asyncio.Event()

    async def gated_execute(sql: str, *args: object) -> object:
        """改对象元数据的语句真正执行完后停住，等测试先取消调用方。"""
        result = await real_execute(sql, *args)  # type: ignore[arg-type]
        if sql.startswith(("INSERT INTO xp_blobs", "DELETE FROM xp_blobs")):
            executed.set()
            await gate.wait()
        return result

    async def cancelled_inside_uow(op: Callable[[], Awaitable[object]]) -> None:
        """在事务里跑 op，语句执行后取消它并吞掉取消，然后提交。"""
        executed.clear()
        gate.clear()
        async with storage.unit_of_work(A):
            task = asyncio.create_task(op())
            await asyncio.wait_for(executed.wait(), 5)
            task.cancel()
            with pytest.raises(asyncio.CancelledError):
                await task
            gate.set()

    try:
        await storage.blobs.put(A, "k", b"old", content_type="text/plain", label=OWNER_LABEL)
        writer.execute = gated_execute  # type: ignore[method-assign,assignment]
        await asyncio.wait_for(cancelled_inside_uow(lambda: storage.blobs.put(
            A, "k", b"new", content_type="text/plain", label=OWNER_LABEL)), 5)
        rows, files = await _blob_rows_and_files(storage, owner_dir)
        assert rows == files and len(rows) == 1  # 行指向存在的文件，旧文件已清
        assert await storage.blobs.get(A, BlobRef("k", 3, "text/plain")) == b"new"
        await asyncio.wait_for(cancelled_inside_uow(lambda: storage.blobs.delete(
            A, BlobRef("k", 3, "text/plain"))), 5)
        writer.execute = real_execute  # type: ignore[method-assign]
        rows, files = await _blob_rows_and_files(storage, owner_dir)
        assert rows == set() and files == set()  # 删除已提交，文件也清了
        with pytest.raises(NotFound):
            await storage.blobs.get(A, BlobRef("k", 3, "text/plain"))
    finally:
        writer.execute = real_execute  # type: ignore[method-assign]
        await storage.close()


async def test_cancel_during_post_commit_cleanup_still_notifies(tmp_path: Path) -> None:
    """提交后的善后期间被取消：提交回调已触发、善后动作照跑完，取消随后抛出，库仍可写。"""
    storage = await SqliteStorage.open(tmp_path / "x.db", blob_dir=tmp_path / "blobs")
    calls: list[int] = []
    storage.on_commit(lambda owner, seq: calls.append(seq))
    in_cleanup, ran = asyncio.Event(), []

    async def slow_cleanup() -> None:
        """模拟慢的善后（如删文件）。"""
        in_cleanup.set()
        await asyncio.sleep(0.2)

    async def second_cleanup() -> None:
        """第二个善后动作：取消后也要跑到。"""
        ran.append("second")

    async def tx() -> None:
        """带事件的事务，登记两个提交后动作。"""
        async with storage.unit_of_work(A) as uow:
            await uow.documents.put(A, "c", "x", {}, label=OWNER_LABEL, expected_version=None)
            uow.events.append("test.Happened", {}, label=OWNER_LABEL)
            uow.tx.add_commit(slow_cleanup)
            uow.tx.add_commit(second_cleanup)

    try:
        task = asyncio.create_task(tx())
        await asyncio.wait_for(in_cleanup.wait(), 5)
        task.cancel()
        with pytest.raises(asyncio.CancelledError):
            await task
        assert calls == [1]
        assert ran == ["second"]
        assert await storage.documents.get(A, "c", "x") is not None
        await asyncio.wait_for(put(storage, A, "c", "after", {}), 5)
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
