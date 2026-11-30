"""SQLite 版存储跑存储契约，并补 SQLite 特有的用例。"""

from __future__ import annotations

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


def test_blob_path_rejects_symlink_escape(tmp_path: Path) -> None:
    """主人目录里的符号链接指到目录外，解析后越界也要拒绝。"""
    (tmp_path / "own_a").mkdir()
    (tmp_path / "own_a" / "link").symlink_to(tmp_path.parent)
    with pytest.raises(ValueError):
        blob_path(tmp_path, "own_a", "link/secret")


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
