"""事件流订阅的真实现：先补发再实时推，缺号先停住、持续太久再越过。

事件的唯一来源是存储的事件日志；``on_commit`` 只是「有新事件了」的提示（只叫醒同一位主人的
订阅），提示丢了由 ``idle_poll_seconds`` 的兜底重读补上。读之前先清提示，读之后才到的提示
不会漏；按 seq 往后读，补发与实时之间不丢不重。

缺号：并发提交时 seq 可能暂时有洞（后一条先可见）。每轮只放出从 ``last+1`` 起连续的前缀；
洞停住等它补上，超过 ``gap_grace_seconds`` 还没补上就记一条 WARNING（只含主人 id 与缺的
seq）并越过，不让一个永久的洞把流卡死。
"""

from __future__ import annotations

import asyncio
import logging
import time
from typing import TYPE_CHECKING

if TYPE_CHECKING:
    from collections.abc import AsyncIterator, Callable

    from server.kernel.events.envelope import EventEnvelope
    from server.kernel.events.memory import EventSource
    from server.kernel.events.ports import EventSubscriber
    from server.kernel.scope import OwnerId, Scope

logger = logging.getLogger(__name__)


def _contiguous_prefix(batch: list[EventEnvelope], last: int) -> list[EventEnvelope]:
    """取 ``batch`` 里从 ``last+1`` 起连续的前缀。"""
    run: list[EventEnvelope] = []
    expected = last + 1
    for envelope in batch:
        if envelope.seq != expected:
            break
        run.append(envelope)
        expected += 1
    return run


class StreamSubscriber:
    """``EventSubscriber`` 的真实现，构造时向存储登记提交提示。"""

    def __init__(self, source: EventSource, *, idle_poll_seconds: float = 5.0,
                 page_size: int = 200, gap_grace_seconds: float = 10.0,
                 monotonic: Callable[[], float] = time.monotonic) -> None:
        """``idle_poll_seconds`` 是没有提示时的兜底重读间隔；``monotonic`` 量缺号的持续时间。"""
        self._source = source
        self._idle = idle_poll_seconds
        self._page_size = page_size
        self._gap_grace = gap_grace_seconds
        self._monotonic = monotonic
        self._wakers: dict[OwnerId, set[asyncio.Event]] = {}
        source.on_commit(self._on_commit)

    def _on_commit(self, owner_id: OwnerId, max_seq: int) -> None:
        """提交提示：只叫醒这位主人的订阅。"""
        for waker in self._wakers.get(owner_id, set()):
            waker.set()

    async def _wait(self, waker: asyncio.Event) -> None:
        """等提示，最多等兜底间隔。"""
        try:
            await asyncio.wait_for(waker.wait(), self._idle)
        except TimeoutError:
            pass  # 没有提示：到点安全重读，不是错误

    async def subscribe(self, scope: Scope, *, after_seq: int) -> AsyncIterator[EventEnvelope]:
        """先补发 ``after_seq`` 之后的，再实时推；关掉迭代器即退订。"""
        waker = asyncio.Event()
        self._wakers.setdefault(scope.owner_id, set()).add(waker)
        last = after_seq
        gap_since: float | None = None
        try:
            while True:
                # 先清提示再读：读之后才到的提示会让下面的等待立刻返回，不会漏
                waker.clear()
                batch = await self._source.read(scope, after_seq=last, limit=self._page_size)
                run = _contiguous_prefix(batch, last)
                for envelope in run:
                    last = envelope.seq
                    yield envelope
                if run:
                    gap_since = None
                    continue  # 有进展就马上再读一轮，读空了才去等
                if batch:
                    # 队首有洞：开始计时，超过宽限就越过（gap_since 归 None 表示已越过）
                    gap_since, last = self._handle_gap(scope, batch[0].seq, last, gap_since)
                    if gap_since is None:
                        continue
                await self._wait(waker)
        finally:
            wakers = self._wakers.get(scope.owner_id, set())
            wakers.discard(waker)
            if not wakers:
                self._wakers.pop(scope.owner_id, None)

    def _handle_gap(self, scope: Scope, next_seq: int, last: int,
                    gap_since: float | None) -> tuple[float | None, int]:
        """处理缺号：返回新的 ``(gap_since, last)``；持续超过宽限就记 WARNING 并越过。"""
        now = self._monotonic()
        if gap_since is None:
            return now, last
        if now - gap_since <= self._gap_grace:
            return gap_since, last
        logger.warning("主人 %s 的事件流缺号 seq %s..%s 超过 %s 秒未补上，越过",
                       scope.owner_id, last + 1, next_seq - 1, self._gap_grace)
        return None, next_seq - 1


if TYPE_CHECKING:

    def _conforms(subscriber: StreamSubscriber) -> EventSubscriber:
        """静态检查：满足 ``EventSubscriber``。"""
        return subscriber
