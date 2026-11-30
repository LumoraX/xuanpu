"""内存版存储跑存储契约。"""

from __future__ import annotations

import asyncio
from typing import TYPE_CHECKING

import pytest

from server.kernel.scope import OWNER_LABEL
from server.kernel.storage.memory import MemoryStorage
from server.kernel.storage.ports import VersionConflict
from tests.contracts.storage_suite import A, StorageContract

if TYPE_CHECKING:
    from server.kernel.scope import OwnerId
    from server.kernel.storage.ports import Storage


class TestMemoryStorage(StorageContract):
    """``MemoryStorage`` 的契约测试。"""

    async def make_storage(self) -> Storage:
        """每条用例一个新的内存存储。"""
        return MemoryStorage()


async def test_commit_time_version_check_rejects_interleaved_write() -> None:
    """两个事务交错：后提交的那个在提交时发现版本已变，整体回滚（事件也不落）。

    交错写法会让 SQLite 的写锁互等，所以只在内存版单独测。
    """
    storage = MemoryStorage()
    async with storage.unit_of_work(A) as uow:
        await uow.documents.put(A, "c", "x", {"v": 1}, label=OWNER_LABEL, expected_version=None)
    started, proceed = asyncio.Event(), asyncio.Event()

    async def slow_tx() -> None:
        """慢事务：改完先等，等快事务提交后再提交。"""
        async with storage.unit_of_work(A) as slow:
            await slow.documents.put(A, "c", "x", {"v": "slow"}, label=OWNER_LABEL,
                                     expected_version=1)
            slow.events.append("test.Happened", {}, label=OWNER_LABEL)
            started.set()
            await proceed.wait()

    slow_task = asyncio.create_task(slow_tx())
    await started.wait()
    async with storage.unit_of_work(A) as fast:
        await fast.documents.put(A, "c", "x", {"v": "fast"}, label=OWNER_LABEL,
                                 expected_version=1)
    proceed.set()
    with pytest.raises(VersionConflict):
        await slow_task
    got = await storage.documents.get(A, "c", "x")
    assert got is not None
    assert (got.version, got.body) == (2, {"v": "fast"})
    assert await storage.read_events(A) == []


async def test_unit_of_work_unusable_after_exit() -> None:
    """事务结束后再用它写，明确报错。"""
    storage = MemoryStorage()
    async with storage.unit_of_work(A) as uow:
        pass
    with pytest.raises(RuntimeError, match="事务不在进行中"):
        uow.events.append("test.Happened", {}, label=OWNER_LABEL)


async def test_failing_listener_does_not_break_commit_or_others() -> None:
    """一个提交回调出错：事务照样提交，其他回调照样收到。"""
    storage = MemoryStorage()
    calls: list[int] = []

    def broken(owner: OwnerId, seq: int) -> None:
        raise RuntimeError("boom")

    storage.on_commit(broken)
    storage.on_commit(lambda owner, seq: calls.append(seq))
    async with storage.unit_of_work(A) as uow:
        uow.events.append("test.Happened", {}, label=OWNER_LABEL)
    assert calls == [1]
    assert [e.seq for e in await storage.read_events(A)] == [1]
