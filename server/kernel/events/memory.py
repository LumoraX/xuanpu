"""进程内的事件订阅与处理器分发：测试与单进程试跑用，持久的分发器归 L3。

事件的唯一来源是存储的事件日志（``EventReader``）；``Storage.on_commit`` 的回调只是「有新事件了」
的提示，收到提示再按 seq 去读，所以提示丢了、重了都不影响正确性。

订阅（``subscribe``）：先读 ``after_seq`` 之后的，读完就等提示，醒来接着从最后一条的 seq 往后读。
等之前先清掉提示、再读，提示在读之后才到也不会漏；按 seq 往后读，所以补发与实时之间不丢不重。

处理器（``on``）：每位主人一个分发任务，按 seq 把事件依次交给登记了该类型的处理器，同一主人
同一时刻只处理一条，不同主人并行。每个处理器名字对每位主人记一个游标（处理到的 seq），并按
``event_id`` 记下处理过的事件，重投的事件不再执行（至少一次 + 框架去重）。游标只在内存里，
从 0 开始：处理器登记之前已提交的事件，下一次分发时也会交给它。

处理器抛异常：记日志，这个处理器对这位主人停在这条事件上，后面的事件先不给它（不跳过、
不乱序），别的处理器照常；下一次提示（新的提交，或 ``redeliver``）时从这条重试。
"""

from __future__ import annotations

import asyncio
import copy
import logging
from dataclasses import replace
from typing import TYPE_CHECKING, Protocol

from server.kernel.events.ports import EventReader
from server.kernel.events.registry import registered

if TYPE_CHECKING:
    from collections.abc import AsyncIterator, Awaitable, Callable

    from server.kernel.events.envelope import EventEnvelope
    from server.kernel.events.ports import EventHandlerRegistry, EventSubscriber
    from server.kernel.scope import OwnerId, Scope, ScopeIssuer

logger = logging.getLogger(__name__)

type Handler = Callable[[EventEnvelope], Awaitable[None]]
"""事件处理器。"""

BUS_ACTOR = "kernel.event_bus"
"""分发任务读事件日志时用的系统执行者 id。"""


class EventSource(EventReader, Protocol):
    """事件总线要的存储能力：读事件日志，外加提交提示（三份存储都满足）。"""

    def on_commit(self, listener: Callable[[OwnerId, int], None]) -> None:
        """登记提交回调（主人，本次最大 seq）。"""
        ...


class InMemoryEventBus:
    """进程内的 ``EventSubscriber`` 与 ``EventHandlerRegistry``。

    ``source`` 是存储（读事件并给提交提示）；``issuer`` 签发分发任务读日志用的系统作用域；
    ``page_size`` 是每次从日志读的条数。
    """

    def __init__(self, source: EventSource, *, issuer: ScopeIssuer,
                 page_size: int = 500) -> None:
        """挂上存储的提交回调。"""
        self._source = source
        self._issuer = issuer
        self._page_size = page_size
        self._wakers: dict[OwnerId, set[asyncio.Event]] = {}
        self._handlers: dict[str, dict[str, Handler]] = {}
        """处理器名字 → 事件类型 → 处理器。"""
        self._cursors: dict[tuple[str, OwnerId], int] = {}
        self._done: dict[str, set[str]] = {}
        """处理器名字 → 处理成功的 event_id。"""
        self._drains: dict[OwnerId, asyncio.Task[None]] = {}
        self._again: set[OwnerId] = set()
        source.on_commit(self._on_commit)

    # ---- 订阅 ----

    async def subscribe(self, scope: Scope, *, after_seq: int) -> AsyncIterator[EventEnvelope]:
        """先补发 ``after_seq`` 之后的，再实时推；关掉迭代器即退订。"""
        waker = asyncio.Event()
        self._wakers.setdefault(scope.owner_id, set()).add(waker)
        last = after_seq
        try:
            while True:
                # 先清提示再读：读之后才到的提示会把下面的 wait 叫醒，不会漏
                waker.clear()
                batch = await self._source.read(scope, after_seq=last, limit=self._page_size)
                for envelope in batch:
                    last = envelope.seq
                    yield envelope
                if not batch:
                    await waker.wait()
        finally:
            wakers = self._wakers.get(scope.owner_id, set())
            wakers.discard(waker)
            if not wakers:
                self._wakers.pop(scope.owner_id, None)

    # ---- 处理器 ----

    def on(self, type: str, handler: Handler, *, name: str) -> None:
        """登记 ``name`` 处理 ``type``；类型没登记抛 ``UnknownEventType``，同名同类型重复登记抛
        ``ValueError``。一个名字可以处理多种类型，它们共用这位主人的游标与顺序。"""
        registered(type)
        by_type = self._handlers.setdefault(name, {})
        if type in by_type:
            raise ValueError(f"处理器 {name!r} 已登记过事件 {type!r}")
        by_type[type] = handler
        self._done.setdefault(name, set())

    def redeliver(self, owner_id: OwnerId, *, after_seq: int = 0) -> None:
        """把各处理器对这位主人的游标退回 ``after_seq`` 并重新分发（模拟分发器丢了游标后重投）。

        处理过的事件按 ``event_id`` 去重，不会再执行；之前失败停住的处理器从停住的那条重试。
        """
        for name in self._handlers:
            key = (name, owner_id)
            self._cursors[key] = min(self._cursors.get(key, 0), after_seq)
        self._kick(owner_id)

    async def idle(self) -> None:
        """等到眼下所有分发任务都做完（含做的过程中又来的提示）。"""
        while self._drains:
            await asyncio.gather(*self._drains.values())

    async def aclose(self) -> None:
        """取消还在跑的分发任务。"""
        tasks = list(self._drains.values())
        for task in tasks:
            task.cancel()
        await asyncio.gather(*tasks, return_exceptions=True)

    # ---- 分发 ----

    def _on_commit(self, owner_id: OwnerId, max_seq: int) -> None:
        """提交提示：叫醒这位主人的订阅，并安排分发。"""
        for waker in self._wakers.get(owner_id, set()):
            waker.set()
        if self._handlers:
            self._kick(owner_id)

    def _kick(self, owner_id: OwnerId) -> None:
        """这位主人没有分发任务就起一个；正在分发就让它做完再来一轮。"""
        task = self._drains.get(owner_id)
        if task is not None and not task.done():
            self._again.add(owner_id)
            return
        self._drains[owner_id] = asyncio.get_running_loop().create_task(self._drain(owner_id))

    async def _drain(self, owner_id: OwnerId) -> None:
        """分发这位主人的事件，直到没有新的提示；读日志出错只记日志，等下次提示再来。"""
        try:
            while True:
                self._again.discard(owner_id)
                try:
                    await self._drain_once(owner_id)
                except Exception:
                    logger.exception("事件分发出错（主人 %s），等下次提示重试", owner_id)
                # 这里到函数返回之间没有 await：_kick 看到的要么是还要再来一轮，要么是任务已结束
                if owner_id not in self._again:
                    return
        finally:
            if self._drains.get(owner_id) is asyncio.current_task():
                del self._drains[owner_id]

    async def _drain_once(self, owner_id: OwnerId) -> None:
        """从各处理器游标里最小的那个往后读，按 seq 逐条交给处理器，直到读空。"""
        scope = await self._issuer.system(owner_id, actor_id=BUS_ACTOR)
        blocked: set[str] = set()
        while True:
            names = [name for name in self._handlers if name not in blocked]
            if not names:
                return
            start = min(self._cursors.get((name, owner_id), 0) for name in names)
            batch = await self._source.read(scope, after_seq=start, limit=self._page_size)
            if not batch:
                return
            for envelope in batch:
                await self._deliver(envelope, names, blocked)

    async def _deliver(self, envelope: EventEnvelope, names: list[str],
                       blocked: set[str]) -> None:
        """把一条事件交给各处理器：已过游标的跳过，处理过的去重，失败的停住（进 ``blocked``）。"""
        for name in names:
            key = (name, envelope.owner_id)
            if name in blocked or self._cursors.get(key, 0) >= envelope.seq:
                continue
            handler = self._handlers[name].get(envelope.type)
            if handler is not None and envelope.event_id not in self._done[name]:
                try:
                    # 每个处理器拿自己的副本，改了也不影响别的处理器
                    await handler(replace(envelope, payload=copy.deepcopy(envelope.payload)))
                except Exception:
                    logger.exception(
                        "处理器 %s 处理事件出错（主人 %s，seq %s，%s），停在这条等重试",
                        name, envelope.owner_id, envelope.seq, envelope.type)
                    blocked.add(name)
                    continue
                self._done[name].add(envelope.event_id)
            self._cursors[key] = envelope.seq


if TYPE_CHECKING:

    def _conforms_subscriber(bus: InMemoryEventBus) -> EventSubscriber:
        """静态检查：满足 ``EventSubscriber``。"""
        return bus

    def _conforms_registry(bus: InMemoryEventBus) -> EventHandlerRegistry:
        """静态检查：满足 ``EventHandlerRegistry``。"""
        return bus
