"""假时钟与内存版定时器：可控时间，到点触发的方式与真实现一致。

``FakeScheduler`` 把定时存成存储里的文档（集合 ``workflow.timer``，id 即 key），所以天然按主人
隔离，且换一个 ``FakeScheduler`` 指向同一个存储就等于「重启」（定时不丢）。触发是一个事务：
删掉定时文档并追加 ``workflow.TimerFired``，两者同生共死，每个时点只触发一次。

触发时需要主人的作用域：本假实现注入一个 ``ScopeIssuer``（默认 ``FakeScopeIssuer``），触发时
按 ``storage.owners()`` 枚举主人并签发系统作用域，而不是在 schedule 时把调用者的作用域存下来。
理由：作用域带执行者，存进文档会把一次性的凭证变成持久数据；重启后也只有签发器能重新给出作用域，
真实现（L3）同样得走这条路，契约测试因此也能覆盖「重启后补发」。
"""

from __future__ import annotations

import logging
from datetime import UTC, datetime, timedelta
from typing import TYPE_CHECKING, Any

from server.kernel.scope import OWNER_LABEL, OwnerInactive
from server.kernel.storage.ports import NotFound, VersionConflict
from server.kernel.workflow import events as _events  # noqa: F401  导入即登记 TimerFired
from server.kernel.workflow.ports import Timer
from tests.fakes.scope import FakeScopeIssuer

if TYPE_CHECKING:
    from collections.abc import Mapping

    from server.kernel.scope import Scope, ScopeIssuer
    from server.kernel.storage.ports import Document, Storage

logger = logging.getLogger(__name__)

COLLECTION = "workflow.timer"
"""定时文档所在的集合。"""

_PAGE = 100
_RETRIES = 10
"""与别的写者争用时的最大重试次数。"""


def _utc(at: datetime) -> datetime:
    """要求带时区，并换成 UTC（存成同一种字符串才能按字典序比较）。"""
    if at.tzinfo is None:
        raise ValueError("定时的时间必须带时区")
    return at.astimezone(UTC)


class FakeClock:
    """可控时钟：``advance`` 推进时间，并让登记过的调度器触发到点的定时。"""

    def __init__(self, now: datetime) -> None:
        """起始时间必须带时区。"""
        self._now = _utc(now)
        self._listeners: list[FakeScheduler] = []

    @property
    def now(self) -> datetime:
        """当前时间（UTC）。"""
        return self._now

    def attach(self, scheduler: FakeScheduler) -> None:
        """登记一个调度器，时间推进后由它触发到点的定时。"""
        self._listeners.append(scheduler)

    def detach(self, scheduler: FakeScheduler) -> None:
        """撤掉一个调度器（模拟它停机）；之后时间推进不再叫它。"""
        self._listeners.remove(scheduler)

    async def advance(self, seconds: float) -> None:
        """把时间向前推 ``seconds`` 秒，然后触发所有到点的定时（按时间先后）。"""
        if seconds < 0:
            raise ValueError("时间不能倒退")
        self._now += timedelta(seconds=seconds)
        for scheduler in list(self._listeners):
            await scheduler.fire_due()


def _timer_of(doc: Document) -> Timer:
    """文档还原成 ``Timer``。"""
    body = doc.body
    return Timer(key=body["key"], at=datetime.fromisoformat(body["at"]), topic=body["topic"],
                 payload=dict(body["payload"]))


class FakeScheduler:
    """内存版（其实是存储版）定时器：满足 ``Scheduler`` 端口。"""

    def __init__(self, clock: FakeClock, storage: Storage, *,
                 issuer: ScopeIssuer | None = None) -> None:
        """依赖时钟、存储与作用域签发器；构造即挂到时钟上。"""
        self._clock = clock
        self._storage = storage
        self._issuer: ScopeIssuer = issuer or FakeScopeIssuer()
        clock.attach(self)

    @property
    def clock(self) -> FakeClock:
        """这个调度器挂着的时钟（只读）；测试与评测用它推进时间。"""
        return self._clock

    def close(self) -> None:
        """停机：从时钟上摘掉；停机期间时间照走，重启后新实例补发错过的定时。"""
        self._clock.detach(self)

    async def schedule(self, scope: Scope, *, key: str, at: datetime, topic: str,
                       payload: Mapping[str, Any]) -> None:
        """登记或改期：同 key 的旧定时被整体替换。

        语义：返回之后，``at`` 处必有一个待办定时，除非它此后已触发。和别的写者（另一次
        schedule、到点的触发）竞争而版本冲突或旧文档被抽走时，重读重写，至多 ``_RETRIES`` 次；
        输给触发的改期会重新建出新时间的定时。
        """
        body = {"key": key, "at": _utc(at).isoformat(), "topic": topic, "payload": dict(payload)}
        for _ in range(_RETRIES):
            try:
                async with self._storage.unit_of_work(scope) as uow:
                    old = await uow.documents.get(scope, COLLECTION, key)
                    await uow.documents.put(scope, COLLECTION, key, body, label=OWNER_LABEL,
                                            expected_version=None if old is None else old.version)
                return
            except (VersionConflict, NotFound):
                continue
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
        """这位主人尚未触发的定时，按时间升序。"""
        where = None if topic is None else {"topic": topic}
        return [_timer_of(doc) for doc in await self._all(scope, where)]

    async def fire_due(self) -> int:
        """触发所有主人名下已到点的定时（也用于「重启」后补发）；返回触发条数。

        主人不是 active（签发器抛 ``OwnerInactive``）时跳过他，其余主人照常触发；他的定时原样留着，
        恢复 active 后的下一轮补发。每一轮只记一条日志，列出这轮跳过的主人。
        """
        now = self._clock.now
        due: list[tuple[datetime, Scope, Document]] = []
        skipped: list[str] = []
        async for owner in self._storage.owners():
            try:
                scope = await self._issuer.system(owner, actor_id="scheduler")
            except OwnerInactive:
                skipped.append(owner)
                continue
            for doc in await self._all(scope, {"at": {"$lte": now.isoformat()}}):
                due.append((_timer_of(doc).at, scope, doc))
        if skipped:
            logger.warning("这轮跳过了不是 active 的主人的定时：%s", "、".join(skipped))
        due.sort(key=lambda item: item[0])
        fired = 0
        for at, scope, doc in due:
            fired += await self._fire(scope, doc, at, now)
        return fired

    async def _fire(self, scope: Scope, doc: Document, at: datetime, now: datetime) -> int:
        """一个事务里删定时、投事件；别人抢先触发了（版本冲突或已不存在）就算了。"""
        timer = _timer_of(doc)
        try:
            async with self._storage.unit_of_work(scope) as uow:
                await uow.documents.delete(scope, COLLECTION, doc.id,
                                           expected_version=doc.version)
                uow.events.append("workflow.TimerFired", {
                    "key": timer.key, "topic": timer.topic, "payload": timer.payload,
                    "late_by_seconds": (now - at).total_seconds()}, label=OWNER_LABEL)
        except (VersionConflict, NotFound):
            return 0
        return 1
