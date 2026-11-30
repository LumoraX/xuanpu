"""持久定时的真实现：定时存成主人名下的文档，内存小顶堆负责「谁先到点」。

存储：集合 ``workflow.timer``，文档 id 即 key，文档体 ``{key, topic, at, payload, generation}``。
``at`` 存成定宽 UTC 字符串（``%Y-%m-%dT%H:%M:%S.%fZ``），字典序即时间序；同 key 再 ``schedule``
是改期，``generation`` 加一。到点触发是一个主人事务：带期望版本删文档并追加
``workflow.TimerFired``，两者同生共死，所以每个时点只触发一次、重启后不丢也不重发。

触发顺序（本线定下的约定）：同一轮里到点的定时按 ``(at, owner_id, key)`` 字典序触发，
也就是先按到点时间，同一时刻再按主人 id、最后按 key。

堆只是加速结构，正确性靠「出堆时重读文档」：堆里允许有重复和过期条目（改期后旧条目还在），
出堆时文档没了就跳过，文档的 ``at`` 晚于现在也跳过。堆在第一次 ``fire_due`` 时经
``storage.owners()`` 懒加载一次（启动重建），之后 ``schedule`` 直接压堆，不再遍历全部主人。
签发 ``OwnerInactive`` 的主人本轮跳过、条目放回堆，恢复后下一轮补发；启动时没能加载的主人
会在之后每一轮重试加载。

时钟由构造函数注入（``now``，带时区）；``run()`` 是工作者循环，``close()`` 后返回。
"""

from __future__ import annotations

import asyncio
import heapq
import json
import logging
import math
from datetime import UTC, datetime
from typing import TYPE_CHECKING, Any

from server.kernel.scope import OWNER_LABEL, OwnerId, OwnerInactive
from server.kernel.storage.ports import NotFound, VersionConflict
from server.kernel.workflow import events as _events  # noqa: F401  导入即登记 TimerFired
from server.kernel.workflow.ports import Timer

if TYPE_CHECKING:
    from collections.abc import Callable, Mapping

    from server.kernel.scope import Scope, ScopeIssuer
    from server.kernel.storage.ports import Document, Storage

logger = logging.getLogger(__name__)

COLLECTION = "workflow.timer"
"""定时文档所在的集合。"""

PAYLOAD_LIMIT_BYTES = 4096
"""载荷序列化后的字节上限。"""

SCHEDULER_ACTOR = "workflow.scheduler"
"""签发系统作用域时用的执行者名。"""

_PAGE = 100
_RETRIES = 10
_TIME_FORMAT = "%Y-%m-%dT%H:%M:%S.%fZ"

_HeapItem = tuple[str, str, str]
"""堆条目：(at 字符串, owner_id, key)。"""


def _utc(at: datetime) -> datetime:
    """要求带时区，并换成 UTC。"""
    if at.tzinfo is None:
        raise ValueError("定时的时间必须带时区")
    return at.astimezone(UTC)


def _format(at: datetime) -> str:
    """UTC 时间存成定宽字符串。"""
    return _utc(at).strftime(_TIME_FORMAT)


def _parse(text: str) -> datetime:
    """定宽字符串还原成带时区的时间。"""
    return datetime.strptime(text, _TIME_FORMAT).replace(tzinfo=UTC)


def _timer_of(doc: Document) -> Timer:
    """文档还原成 ``Timer``。"""
    body = doc.body
    return Timer(key=body["key"], at=_parse(body["at"]), topic=body["topic"],
                 payload=dict(body["payload"]))


class DurableScheduler:
    """持久定时器：满足 ``Scheduler`` 端口。"""

    def __init__(self, storage: Storage, *, issuer: ScopeIssuer, now: Callable[[], datetime],
                 tick_seconds: float = 1.0) -> None:
        """依赖存储、作用域签发器与注入的时钟；``tick_seconds`` 是工作者循环的最长睡眠。"""
        self._storage = storage
        self._issuer = issuer
        self._now = now
        self._tick = tick_seconds
        self._heap: list[_HeapItem] = []
        self._loaded = False
        self._unloaded: set[OwnerId] = set()
        """启动加载时因不是 active 而没读到定时的主人，之后每轮重试。"""
        self._last_skipped: frozenset[str] = frozenset()
        self._closed = asyncio.Event()
        self._wake = asyncio.Event()

    def close(self) -> None:
        """停机：``run()`` 返回，之后 ``fire_due`` 不再触发。"""
        self._closed.set()

    # ---- 端口：登记、取消、查询 ----

    async def schedule(self, scope: Scope, *, key: str, at: datetime, topic: str,
                       payload: Mapping[str, Any]) -> None:
        """登记或改期：同 (主人, key) 整体替换，``generation`` 加一；与别的写者争用时重试。"""
        at_text = _format(at)
        body_payload = dict(payload)
        if len(json.dumps(body_payload, ensure_ascii=False).encode()) > PAYLOAD_LIMIT_BYTES:
            raise ValueError(f"定时载荷超过 {PAYLOAD_LIMIT_BYTES} 字节（4KB）上限，请只放引用")
        for _ in range(_RETRIES):
            try:
                async with self._storage.unit_of_work(scope) as uow:
                    old = await uow.documents.get(scope, COLLECTION, key)
                    generation = 1 if old is None else int(old.body["generation"]) + 1
                    body = {"key": key, "topic": topic, "at": at_text, "payload": body_payload,
                            "generation": generation}
                    await uow.documents.put(scope, COLLECTION, key, body, label=OWNER_LABEL,
                                            expected_version=None if old is None else old.version)
            except (VersionConflict, NotFound):
                continue
            heapq.heappush(self._heap, (at_text, scope.owner_id, key))
            self._wake.set()
            return
        raise VersionConflict(f"定时 {key!r} 改期争用过多，重试 {_RETRIES} 次仍失败")

    async def cancel(self, scope: Scope, *, key: str) -> bool:
        """取消；没有这个定时（含刚被触发抢先删掉）返回 False；与改期争用时重试。"""
        for _ in range(_RETRIES):
            try:
                async with self._storage.unit_of_work(scope) as uow:
                    old = await uow.documents.get(scope, COLLECTION, key)
                    if old is None:
                        return False
                    await uow.documents.delete(scope, COLLECTION, key,
                                               expected_version=old.version)
                return True
            except NotFound:
                return False
            except VersionConflict:
                continue
        raise VersionConflict(f"定时 {key!r} 取消争用过多，重试 {_RETRIES} 次仍失败")

    async def _all(self, scope: Scope, where: Mapping[str, Any] | None) -> list[Document]:
        """翻页取出符合条件的全部定时文档，按时间升序。"""
        docs: list[Document] = []
        after: str | None = None
        while True:
            page = await self._storage.documents.query(
                scope, COLLECTION, where=where, order_by="at", limit=_PAGE, after=after)
            docs.extend(page.items)
            if page.next_after is None:
                return docs
            after = page.next_after

    async def pending(self, scope: Scope, *, topic: str | None = None) -> list[Timer]:
        """这位主人尚未触发的定时，按时间升序；可按 topic 过滤。"""
        where = None if topic is None else {"topic": topic}
        return [_timer_of(doc) for doc in await self._all(scope, where)]

    # ---- 触发 ----

    async def _load_owner(self, owner: OwnerId, skipped: list[str]) -> None:
        """把一位主人名下的全部定时压进堆；不是 active 就记下，之后重试。"""
        try:
            scope = await self._issuer.system(owner, actor_id=SCHEDULER_ACTOR)
        except OwnerInactive:
            self._unloaded.add(owner)
            skipped.append(owner)
            return
        self._unloaded.discard(owner)
        for doc in await self._all(scope, None):
            heapq.heappush(self._heap, (doc.body["at"], owner, doc.id))

    async def _load_owner_isolated(self, owner: OwnerId, skipped: list[str]) -> None:
        """加载一位主人；普通异常记日志并列入待重试，不拦其他主人。"""
        try:
            await self._load_owner(owner, skipped)
        except Exception:
            logger.exception("加载主人 %s 的定时失败，下一轮重试", owner)
            self._unloaded.add(owner)

    async def _ensure_loaded(self, skipped: list[str]) -> None:
        """第一次遍历全部主人建堆；之后只重试当时没加载成的主人。

        单个主人加载失败只影响他自己（记日志、列入 ``_unloaded``）；``owners()`` 本身失败
        则整体未完成，下一轮从头再来。
        """
        if not self._loaded:
            async for owner in self._storage.owners():
                await self._load_owner_isolated(owner, skipped)
            self._loaded = True
            return
        for owner in sorted(self._unloaded):
            await self._load_owner_isolated(owner, skipped)

    async def fire_due(self) -> int:
        """触发全部到点的定时，返回条数；停机后返回 0。

        出堆逐条处理：文档没了跳过；``at`` 晚于现在（改期后留在堆里的旧条目）跳过；
        主人不是 active 的条目本轮放回堆；单条出错（普通异常）记日志后同样放回，不拦后面的定时，每轮只记一条日志列出这轮跳过的主人。
        """
        if self._closed.is_set():
            return 0
        now = self._now()
        now_text = _format(now)
        skipped: list[str] = []
        await self._ensure_loaded(skipped)
        scopes: dict[OwnerId, Scope | None] = {}
        held: list[_HeapItem] = []
        fired = 0
        try:
            while self._heap and self._heap[0][0] <= now_text:
                item = heapq.heappop(self._heap)
                try:
                    scope = await self._scope_for(OwnerId(item[1]), scopes, skipped)
                    if scope is None:
                        held.append(item)
                        continue
                    fired += await self._fire_item(scope, item[2], now)
                except Exception:
                    # 单条隔离：记日志（只含主人与 key，不含载荷），留在待办里下一轮重试，
                    # 不拦住后面的定时
                    logger.exception("定时触发失败，留待下一轮重试：主人 %s，key %s",
                                     item[1], item[2])
                    held.append(item)
                except BaseException:
                    # 取消等：正在处理的条目放回堆再往外抛，不能丢
                    heapq.heappush(self._heap, item)
                    raise
        finally:
            for item in held:
                heapq.heappush(self._heap, item)
        self._log_skipped(skipped)
        return fired

    def _log_skipped(self, skipped: list[str]) -> None:
        """跳过的主人集合有变化时才记一条日志，免得每轮刷屏。"""
        current = frozenset(skipped)
        if current != self._last_skipped and current:
            logger.warning("这轮跳过了不是 active 的主人的定时：%s", "、".join(sorted(current)))
        self._last_skipped = current

    async def _scope_for(self, owner: OwnerId, cache: dict[OwnerId, Scope | None],
                         skipped: list[str]) -> Scope | None:
        """本轮内缓存地签发系统作用域；主人不是 active 返回 None。"""
        if owner not in cache:
            try:
                cache[owner] = await self._issuer.system(owner, actor_id=SCHEDULER_ACTOR)
            except OwnerInactive:
                cache[owner] = None
                skipped.append(owner)
        return cache[owner]

    async def _fire_item(self, scope: Scope, key: str, now: datetime) -> int:
        """读文档判到点，在主人事务里删文档并投事件；冲突则重读再判。"""
        for _ in range(_RETRIES):
            doc = await self._storage.documents.get(scope, COLLECTION, key)
            if doc is None or doc.body["at"] > _format(now):
                return 0
            timer = _timer_of(doc)
            late = float(math.floor(max(0.0, (now - timer.at).total_seconds())))
            try:
                async with self._storage.unit_of_work(scope) as uow:
                    await uow.documents.delete(scope, COLLECTION, key,
                                               expected_version=doc.version)
                    uow.events.append("workflow.TimerFired", {
                        "key": timer.key, "topic": timer.topic, "payload": timer.payload,
                        "late_by_seconds": late}, label=OWNER_LABEL)
            except (VersionConflict, NotFound):
                continue
            return 1
        raise VersionConflict(f"定时 {key!r} 触发争用过多，重试 {_RETRIES} 次仍失败")

    # ---- 工作者循环 ----

    async def run(self) -> None:
        """工作者循环：每轮 ``fire_due``，睡到下一个到点或一个 tick；``close()`` 后返回。

        ``fire_due`` 抛错只记 ``logger.exception``，下一轮再来（单轮失败不拖垮循环）。
        """
        while not self._closed.is_set():
            try:
                await self.fire_due()
            except Exception:  # noqa: BLE001  单轮失败隔离：记日志，下一轮重来
                logger.exception("定时触发一轮失败，下一轮重试")
            await self._sleep()

    async def _sleep(self) -> None:
        """睡 ``min(tick, 到下一个到点)``；停机或有新定时登记时提前醒。"""
        delay = self._tick
        if self._heap:
            until = (_parse(self._heap[0][0]) - self._now()).total_seconds()
            if until > 0:  # 已到点还留在堆里的是被跳过的主人，不要空转
                delay = min(delay, until)
        self._wake.clear()
        waiters = [asyncio.ensure_future(self._closed.wait()),
                   asyncio.ensure_future(self._wake.wait())]
        try:
            await asyncio.wait(waiters, timeout=delay, return_when=asyncio.FIRST_COMPLETED)
        finally:
            for waiter in waiters:
                waiter.cancel()
