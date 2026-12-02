"""``StreamSubscriber`` 与 ``StreamPresence`` 的专项用例。"""

from __future__ import annotations

import asyncio
import logging
from datetime import UTC, datetime, timedelta
from typing import TYPE_CHECKING, Any

import pytest

from server.kernel.events.envelope import EventEnvelope
from server.kernel.events.presence import StreamPresence
from server.kernel.events.subscriber import StreamSubscriber
from server.kernel.scope import OWNER_LABEL, Actor
from server.kernel.storage.memory import MemoryStorage
from server.kernel.storage.sqlite import SqliteStorage
from tests.contracts.events_suite import A, commit, take
from tests.fakes.events import Happened as _Happened  # noqa: F401  导入即登记测试事件

if TYPE_CHECKING:
    from collections.abc import Callable
    from pathlib import Path

    from server.kernel.scope import OwnerId, Scope

T0 = datetime(2026, 11, 30, 9, tzinfo=UTC)


def _env(seq: int) -> EventEnvelope:
    """造一条给假来源用的事件。"""
    return EventEnvelope(f"e{seq}", "own_a", seq, "test.Happened", Actor("owner", "own_a"),
                         OWNER_LABEL, T0, None, None, {})


class _FakeSource:
    """可控的事件来源：``read`` 返回固定列表里 seq 大于 after_seq 的；提示回调不自动触发。"""

    def __init__(self, seqs: list[int]) -> None:
        """记下现有的 seq。"""
        self.seqs = seqs
        self.listeners: list[Callable[[OwnerId, int], None]] = []

    async def read(self, scope: Scope, *, after_seq: int = 0, limit: int = 500,
                   types: Any = None) -> list[EventEnvelope]:
        """按 seq 升序读。"""
        return [_env(s) for s in self.seqs if s > after_seq][:limit]

    def on_commit(self, listener: Callable[[OwnerId, int], None]) -> None:
        """只记下回调。"""
        self.listeners.append(listener)


@pytest.mark.parametrize("kind", ["memory", "sqlite"])
async def test_replay_then_live_on_memory_and_sqlite(kind: str, tmp_path: Path) -> None:
    """先补发 3,4,5，再实时收到新提交的 6。"""
    storage = (MemoryStorage() if kind == "memory"
               else await SqliteStorage.open(tmp_path / "x.db", blob_dir=tmp_path / "b"))
    sub = StreamSubscriber(storage)
    await commit(storage, A, 5)
    stream = sub.subscribe(A, after_seq=2)
    assert await take(stream, 3) == [3, 4, 5]
    await commit(storage, A)
    assert await take(stream, 1) == [6]
    await stream.aclose()
    if isinstance(storage, SqliteStorage):
        await storage.close()


async def test_presence_grace() -> None:
    """断开后 60 秒宽限内在线，之后离线；流数按开关计，多关一次抛错。"""
    now = T0
    presence = StreamPresence(now=lambda: now)
    presence.connect("own_a", T0)
    presence.connect("own_a", T0)
    presence.disconnect("own_a", T0)
    now = T0 + timedelta(seconds=100)
    assert await presence.online(A) is True  # 还剩一条流
    presence.disconnect("own_a", T0)
    now = T0 + timedelta(seconds=59)
    assert await presence.online(A) is True
    now = T0 + timedelta(seconds=61)
    assert await presence.online(A) is False
    with pytest.raises(RuntimeError):
        presence.disconnect("own_a", T0)
    with pytest.raises(RuntimeError):
        presence.disconnect("own_x", T0)


async def test_gap_holds_then_skips_after_grace(caplog: pytest.LogCaptureFixture) -> None:
    """缺号先停住，持续超过宽限后越过并记一条 WARNING（不含事件内容）。"""
    clock = [0.0]
    source = _FakeSource([1, 3])
    sub = StreamSubscriber(source, idle_poll_seconds=0.02, gap_grace_seconds=10.0,
                           monotonic=lambda: clock[0])
    stream = sub.subscribe(A, after_seq=0)
    assert await take(stream, 1) == [1]
    with pytest.raises(TimeoutError):
        await asyncio.wait_for(anext(stream), 0.2)
    # wait_for 取消了 anext，生成器已结束；重新订阅并推进时钟
    stream = sub.subscribe(A, after_seq=1)
    first = asyncio.ensure_future(anext(stream))
    await asyncio.sleep(0.1)
    assert not first.done()
    clock[0] = 11.0
    with caplog.at_level(logging.WARNING):
        assert (await asyncio.wait_for(first, 1)).seq == 3
    warnings = [r for r in caplog.records if r.levelno == logging.WARNING]
    assert len(warnings) == 1
    assert "own_a" in warnings[0].getMessage()
    await stream.aclose()


async def test_poll_without_hint() -> None:
    """来源不给提示时，靠 idle_poll_seconds 兜底读到新事件。"""
    source = _FakeSource([])
    sub = StreamSubscriber(source, idle_poll_seconds=0.05)
    stream = sub.subscribe(A, after_seq=0)
    task = asyncio.ensure_future(anext(stream))
    await asyncio.sleep(0.1)
    source.seqs.append(1)
    assert (await asyncio.wait_for(task, 1)).seq == 1
    await stream.aclose()


async def test_hint_wakes_only_that_owner() -> None:
    """别的主人的提示不叫醒这位主人的订阅（走兜底之前不会读）。"""
    source = _FakeSource([])
    sub = StreamSubscriber(source, idle_poll_seconds=60)
    stream = sub.subscribe(A, after_seq=0)
    task = asyncio.ensure_future(anext(stream))
    await asyncio.sleep(0.05)
    source.seqs.append(1)
    source.listeners[0]("own_b", 1)
    await asyncio.sleep(0.05)
    assert not task.done()
    source.listeners[0]("own_a", 1)
    assert (await asyncio.wait_for(task, 1)).seq == 1
    await stream.aclose()
