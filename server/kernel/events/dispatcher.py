"""持久事件分发器：按（主人, 处理器）记游标，至少一次、按 seq 顺序，失败按注入的时钟退避重试。

满足 ``EventHandlerRegistry``。事件的唯一来源是存储的事件日志；``on_commit`` 回调只是「有新事件
了」的提示，对账（``reconcile``，工作者每 ``reconcile_seconds`` 一次）列出全部主人兜底。

游标：每个（主人, 处理器名）一份主人文档 ``events.cursor/<处理器名>``（形状见
``server.kernel.events._cursor``），由分发器用系统作用域（执行者 ``DISPATCH_ACTOR``）在事务里
带期望版本写。读日志时 ``types=`` 只要该处理器登记的类型，起点是这些类型位置的最小值，所以老
处理器名新加一种类型时，该类型更早的事件也会补送；已送过的（seq 不大于所属类型位置）跳过。

调度：每个（主人, 处理器）一个分发任务，同一对串行，不同主人、不同处理器并行；
``asyncio.Semaphore(max_parallel)`` 限同时在送的对数。正在跑的对再被提示只记「再来一轮」。
处理器挂住会一直占着一个名额（本模块不加超时，处理器自己要可取消、别无限等）。

顺序：签发系统作用域读日志 → 逐条 ``await handler(envelope)``（此时分发器自己没有开事务，处理器
可以开）→ 成功后写游标（``attempts`` 清零）。处理器成功后进程内先记下「已送到 seq」，游标写失败
时下轮不重调处理器、只补写游标；进程在两步之间退出则重启后再送一次（至少一次，处理器按
``event_id`` 幂等兜住）。

失败：``attempts`` 加一、``next_attempt_at = now() + backoff``、``error_code`` 记异常类名并写游标，
记 WARNING（处理器名、主人、seq、事件类型、第几次、多久后重试、异常类名；不含 payload，也不含
异常消息，调用帧只记在 DEBUG），只停住这一对。
提交提示与对账都不越过 ``next_attempt_at``：重试只由 ``retry_due``（工作者每 ``tick_seconds`` 一次）
按注入的时钟驱动；``next_attempt_at`` 落在游标里，重启后同样生效。

主人不是 active（``OwnerInactive``）：这一轮跳过，等对账再来。

生命周期：分发只在工作者 ``run()`` 跑着时发生。``run()`` 先挂提交提示、对账一遍（工作者启动前
已提交的事件由这次对账补上），退出时（含被取消）先 ``aclose``：取消并等完在送的任务，之后不再
接提示。组合根停机时先取消工作者、再倒序关资源，所以资源关闭时已经没有处理器在跑。``run()``
只在组合根启动工作者时跑（此时平台已持有单实例权）。
"""

from __future__ import annotations

import asyncio
import contextlib
import contextvars
import logging
from datetime import timedelta
from typing import TYPE_CHECKING

import anyio

from server.kernel.events import _cursor
from server.kernel.events._cursor import CURSOR_COLLECTION
from server.kernel.events.logsafe import log_error
from server.kernel.events.registry import registered
from server.kernel.scope import OwnerInactive

if TYPE_CHECKING:
    from collections.abc import Awaitable, Callable, Mapping, Sequence
    from datetime import datetime

    from server.kernel.events.envelope import EventEnvelope
    from server.kernel.events.ports import EventHandlerRegistry, EventReader
    from server.kernel.scope import OwnerId, Scope, ScopeIssuer
    from server.kernel.storage.ports import Storage

__all__ = ["BACKOFF", "CURSOR_COLLECTION", "DISPATCH_ACTOR", "DurableDispatcher"]

logger = logging.getLogger(__name__)

type Handler = Callable[[EventEnvelope], Awaitable[None]]
"""事件处理器。"""

type _Pair = tuple[OwnerId, str]
"""（主人, 处理器名）。"""

BACKOFF: tuple[float, ...] = (1, 5, 30, 120, 600, 3600)
"""第 n 次失败等 ``BACKOFF[min(n, 6) − 1]`` 秒，之后每小时一次。"""

DISPATCH_ACTOR = "kernel.event_dispatcher"
"""分发器读日志、写游标时用的系统执行者 id。"""


def _log_error(level: int, message: str, *args: object, exc: BaseException) -> None:
    """记一条出错日志：只带异常类名，不带异常消息（见 ``server.kernel.events.logsafe``）。"""
    log_error(logger, level, message, *args, exc=exc)


class _Failed(Exception):  # noqa: N818 —— 内部信号，不是错误
    """这一对在某条事件上失败并已记下退避，本轮停住。"""


class DurableDispatcher:
    """持久事件分发器（满足 ``EventHandlerRegistry``）。"""

    def __init__(self, storage: Storage, reader: EventReader, *, issuer: ScopeIssuer,
                 now: Callable[[], datetime], page_size: int = 200, max_parallel: int = 16,
                 reconcile_seconds: float = 30.0, tick_seconds: float = 1.0,
                 backoff: Sequence[float] = BACKOFF) -> None:
        """依赖存储（事务、文档、主人列表、提交提示）、日志读取、作用域签发与注入的时钟。"""
        if not backoff:
            raise ValueError("backoff 至少要有一档")
        self._storage = storage
        self._reader = reader
        self._issuer = issuer
        self._now = now
        self._page_size = page_size
        self._slots = asyncio.Semaphore(max_parallel)
        self._reconcile_seconds = reconcile_seconds
        self._tick = tick_seconds
        self._backoff = tuple(backoff)
        self._handlers: dict[str, dict[str, Handler]] = {}
        """处理器名 → 事件类型 → 处理器。"""
        self._tasks: dict[_Pair, asyncio.Task[None]] = {}
        self._again: set[_Pair] = set()
        self._retry_at: dict[_Pair, datetime] = {}
        """停在退避里的对与下次可重试的时间；只有 ``retry_due`` 把它们放出来。"""
        self._acked: dict[_Pair, int] = {}
        """处理器已成功、游标还没写上的 seq（游标写失败时下轮只补写，不重调处理器）。"""
        self._counts = {"delivered": 0, "failed": 0}
        self._attached = False
        self._closed = asyncio.Event()

    # ---- 登记与提示 ----

    def on(self, type: str, handler: Handler, *, name: str) -> None:
        """登记 ``name`` 处理 ``type``；类型没登记抛 ``UnknownEventType``，同名同类型重复登记抛
        ``ValueError``。一个名字可以处理多种类型，它们共用这位主人的游标与顺序。"""
        registered(type)
        by_type = self._handlers.setdefault(name, {})
        if type in by_type:
            raise ValueError(f"处理器 {name!r} 已登记过事件 {type!r}")
        by_type[type] = handler

    def attach(self) -> None:
        """挂上存储的提交提示；重复调只挂一次。"""
        if not self._attached:
            self._storage.on_commit(self.kick)
            self._attached = True

    def kick(self, owner_id: OwnerId, max_seq: int = 0) -> None:
        """提示这位主人有新事件：给每个处理器安排一轮分发；停在退避里的对不动。"""
        if self._closed.is_set():
            return
        for name in list(self._handlers):
            pair = (owner_id, name)
            if pair not in self._retry_at:
                self._kick_pair(pair)

    async def reconcile(self) -> None:
        """对账：列出全部主人并提示一遍（兜住丢了的提示与重启）。"""
        if self._closed.is_set() or not self._handlers:
            return
        async for owner_id in self._storage.owners():
            self.kick(owner_id)

    async def retry_due(self) -> None:
        """按注入的时钟放出退避到期的对，重新分发。"""
        if self._closed.is_set():
            return
        now = self._now()
        for pair, at in list(self._retry_at.items()):
            if at <= now:
                del self._retry_at[pair]
                self._kick_pair(pair)

    async def idle(self) -> None:
        """等眼下的分发任务都结束（含途中又来的提示）；不等还没到期的重试。

        已结束的任务顺手清掉（被取消在第一步之前的任务跑不到自己的清理），剩下的都结束就返回。
        """
        while True:
            for pair, task in list(self._tasks.items()):
                if task.done():
                    del self._tasks[pair]
            if not self._tasks:
                return
            await asyncio.gather(*self._tasks.values(), return_exceptions=True)

    def stats(self) -> Mapping[str, int]:
        """计数：送到的条数、失败次数、停在退避里的对数（不含内容）。"""
        return {**self._counts, "blocked": len(self._retry_at)}

    # ---- 工作者 ----

    async def run(self) -> None:
        """工作者循环：attach → reconcile → 每 tick 调 ``retry_due``、
        每 ``reconcile_seconds`` 对账，直到 ``aclose`` 或被取消。单轮出错只记日志，下一轮再来。

        退出时（含被取消）先停分发：取消并等完在送的任务（屏蔽外层取消，等得完），
        所以工作者结束之后不会再有处理器在跑。
        """
        try:
            self.attach()
            loop = asyncio.get_running_loop()
            last_reconcile = loop.time()
            await self._guarded("对账", self.reconcile)
            while not self._closed.is_set():
                # 等到停机或一个 tick 到了；到点超时不是错误
                with contextlib.suppress(TimeoutError):
                    await asyncio.wait_for(self._closed.wait(), self._tick)
                if self._closed.is_set():
                    return
                await self._guarded("到期重试", self.retry_due)
                if loop.time() - last_reconcile >= self._reconcile_seconds:
                    last_reconcile = loop.time()
                    await self._guarded("对账", self.reconcile)
        finally:
            with anyio.CancelScope(shield=True):
                await self.aclose()

    async def _guarded(self, what: str, step: Callable[[], Awaitable[None]]) -> None:
        """跑工作者的一步；普通异常记日志，不拖垮循环。"""
        try:
            await step()
        except Exception as exc:
            _log_error(logging.ERROR, "事件分发器%s失败，下一轮重试", what, exc=exc)

    async def aclose(self) -> None:
        """停机：取消还在跑的分发任务并等它们结束；之后这个实例什么都不做。可重复调。"""
        self._closed.set()
        tasks = list(self._tasks.values())
        for task in tasks:
            task.cancel()
        await asyncio.gather(*tasks, return_exceptions=True)
        # 取消在第一步之前的任务跑不到自己的清理，这里统一清掉
        self._tasks.clear()
        self._again.clear()

    # ---- 分发任务 ----

    def _kick_pair(self, pair: _Pair) -> None:
        """这一对没有分发任务就起一个；正在跑就让它做完再来一轮。"""
        task = self._tasks.get(pair)
        if task is not None and not task.done():
            self._again.add(pair)
            return
        # 用全新的上下文：不继承提交方（可能还挂着已结束事务）的上下文变量
        self._tasks[pair] = asyncio.get_running_loop().create_task(
            self._drain(pair), context=contextvars.Context())

    async def _drain(self, pair: _Pair) -> None:
        """跑这一对，直到没有「再来一轮」；单轮出错只影响这一对，记日志等下次提示或对账。"""
        try:
            while True:
                self._again.discard(pair)
                async with self._slots:
                    await self._round_isolated(pair)
                # 这里到函数返回之间没有 await：_kick_pair 看到的要么是再来一轮，要么是任务已结束
                if pair not in self._again or self._closed.is_set():
                    return
        finally:
            if self._tasks.get(pair) is asyncio.current_task():
                del self._tasks[pair]

    async def _round_isolated(self, pair: _Pair) -> None:
        """跑一轮；主人不是 active 就跳过，其他普通异常记日志（不含事件内容）。"""
        owner_id, name = pair
        try:
            await self._round(owner_id, name)
        except _Failed:
            return  # 已记日志、已写退避
        except OwnerInactive:
            logger.info("主人 %s 不是 active，处理器 %s 本轮跳过，等对账再来", owner_id, name)
        except Exception as exc:
            _log_error(logging.ERROR, "处理器 %s 对主人 %s 的分发出错，等下次提示或对账重试",
                       name, owner_id, exc=exc)

    async def _round(self, owner_id: OwnerId, name: str) -> None:
        """一轮：读游标，退避未到就记下等 ``retry_due``；否则补写已送到的，再按页往后送。"""
        held = self._retry_at.get((owner_id, name))
        if held is not None and held > self._now():
            return  # 进程内记着的退避（游标可能没写上）同样不能越过
        scope = await self._issuer.system(owner_id, actor_id=DISPATCH_ACTOR)
        cursor = await _cursor.load(self._storage, scope, name)
        if cursor.next_attempt_at is not None and cursor.next_attempt_at > self._now():
            self._retry_at[(owner_id, name)] = cursor.next_attempt_at
            return
        handlers = dict(self._handlers[name])
        types = tuple(handlers)
        acked = self._acked.get((owner_id, name))
        if acked is not None:
            await self._record_success(scope, name, cursor, types, acked)
        while await self._page(scope, name, cursor, handlers):
            pass

    async def _page(self, scope: Scope, name: str, cursor: _cursor.Cursor,
                    handlers: Mapping[str, Handler]) -> bool:
        """读一页并逐条送；读到东西返回 True（要接着读），读空返回 False。"""
        types = tuple(handlers)
        batch = await self._reader.read(scope, after_seq=cursor.start(types),
                                        limit=self._page_size, types=types)
        skipped = 0
        for envelope in batch:
            if cursor.passed(envelope.type, envelope.seq):
                # 新类型补发途中遇到老类型已送过的：跳过，位置随下一次写一并推进
                cursor.advance(types, envelope.seq)
                skipped = envelope.seq
                continue
            await self._deliver(scope, name, cursor, handlers[envelope.type], envelope)
            await self._record_success(scope, name, cursor, types, envelope.seq)
            skipped = 0
        if skipped:
            await _cursor.save(self._storage, scope, name, cursor)
        return bool(batch)

    async def _deliver(self, scope: Scope, name: str, cursor: _cursor.Cursor,
                       handler: Handler, envelope: EventEnvelope) -> None:
        """送一条；失败就记退避并抛 ``_Failed`` 停住这一对。"""
        try:
            await handler(envelope)
        except Exception as exc:
            await self._record_failure(scope, name, cursor, envelope, exc)
            raise _Failed from exc
        self._counts["delivered"] += 1
        # 先在进程内记下已送到，游标写失败时下轮只补写、不重调处理器
        self._acked[(envelope.owner_id, name)] = envelope.seq

    async def _record_success(self, scope: Scope, name: str, cursor: _cursor.Cursor,
                              types: Sequence[str], seq: int) -> None:
        """送到 seq：推进位置、清掉失败计数并写游标；写上了才忘掉进程内的「已送到」。"""
        cursor.advance(types, seq)
        cursor.succeed()
        await _cursor.save(self._storage, scope, name, cursor)
        self._acked.pop((scope.owner_id, name), None)
        self._retry_at.pop((scope.owner_id, name), None)

    async def _record_failure(self, scope: Scope, name: str, cursor: _cursor.Cursor,
                              envelope: EventEnvelope, exc: Exception) -> None:
        """失败一次：算退避、记日志、写游标；先在进程内记下退避，游标写不上也不会被提示越过。"""
        attempt = cursor.attempts + 1
        delay = self._backoff[min(attempt, len(self._backoff)) - 1]
        at = self._now() + timedelta(seconds=delay)
        cursor.fail(type(exc).__name__, at)
        self._counts["failed"] += 1
        self._retry_at[(scope.owner_id, name)] = at
        # 只记异常类名，不记消息：消息里可能有 payload 的内容
        _log_error(logging.WARNING,
                   "处理器 %s 处理事件失败（主人 %s，seq %s，%s，第 %s 次），%s 秒后重试",
                   name, scope.owner_id, envelope.seq, envelope.type, attempt, delay, exc=exc)
        await _cursor.save(self._storage, scope, name, cursor)


if TYPE_CHECKING:

    def _conforms(dispatcher: DurableDispatcher) -> EventHandlerRegistry:
        """静态检查：满足 ``EventHandlerRegistry``。"""
        return dispatcher
