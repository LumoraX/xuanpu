"""委托服务：事件溯源，快照与事件同事务落库；开启按来源去重；``expect_by`` 经定时跟进。

定时收敛到快照：每次提交成功后 ``_sync_expect_timer`` 重读当前快照，该有定时就按快照排
（委托未收口、未卡住、最后一步有 ``expect_by``、这一版还没发过超期），否则撤掉，所以迟到的
撤销不会删掉别人刚排的有效定时。``advance`` 带 ``expect_by`` 时仍在提交前先排一次，防止提交后、
同步前崩溃丢跟进；陈旧定时到点经 ``revision`` 检查不发任何事。

提交成功后的定时同步失败不往外抛：写已经落库，抛出去调用方可能重试一个不幂等的推进。只记一条
WARNING（委托 id 与异常类名，不含异常消息），返回已提交的记录；漏排靠提交前已排的定时兜住，漏撤
的定时到点经 ``revision`` 与状态检查不发超期。

已知限制：同一件委托上两个写者的「重读快照」与「排或撤」交错时仍可能竞争；L8 对同一件委托
串行写，所以不处理。
"""

from __future__ import annotations

import hashlib
import json
import logging
from typing import TYPE_CHECKING

from ulid import ULID

from server.contexts.steward.commission import events as _events  # noqa: F401  导入即登记
from server.contexts.steward.commission.domain.model import (
    Change,
    CommissionRecord,
    decide_advance,
    decide_block,
    decide_close,
    decide_open,
    decide_reopen,
    from_body,
    to_body,
)
from server.kernel.errors import NotFoundError
from server.kernel.events.logsafe import log_error
from server.kernel.scope import OWNER_LABEL
from server.kernel.storage.ports import VersionConflict

if TYPE_CHECKING:
    from collections.abc import Awaitable, Callable
    from datetime import datetime

    from server.contexts.steward.commission.api import (
        Blocker,
        Commission,
        CommissionStep,
    )
    from server.kernel.scope import Scope
    from server.kernel.storage.ports import Document, Storage
    from server.kernel.workflow.ports import Scheduler

logger = logging.getLogger(__name__)

COLLECTION = "steward.commission"
"""委托快照所在的集合。"""
SOURCE_COLLECTION = "steward.commission_source"
"""开启去重文档所在的集合。"""
EXPECT_TOPIC = "steward.commission.expect"
"""预期完成时间的定时主题。"""

_RETRIES = 5
"""与别的写者争用同一份快照时的最大重试次数。"""
_OPEN_STATES = ["opened", "dispatched", "accepted", "blocked"]
_PAGE = 100


def expect_key(commission_id: str) -> str:
    """一件委托的预期完成定时的 key。"""
    return f"steward.commission:{commission_id}:expect"


def _source_id(source_message_id: str, brief: str) -> str:
    """去重文档 id：同一来源消息加同一 brief 只开一件。"""
    raw = json.dumps([source_message_id, brief])
    return hashlib.sha256(raw.encode()).hexdigest()[:32]


class CommissionService:
    """满足 ``CommissionApi``；另有 ``reopen`` 与 ``record``。"""

    def __init__(self, storage: Storage, scheduler: Scheduler, *,
                 now: Callable[[], datetime]) -> None:
        """依赖存储、定时端口与注入的时钟（带时区）。"""
        self._storage = storage
        self._scheduler = scheduler
        self._now = now

    # ---- 读 ----

    async def record(self, scope: Scope, commission_id: str) -> CommissionRecord | None:
        """取聚合记录；没有（含别的主人的）返回 None。"""
        doc = await self._storage.documents.get(scope, COLLECTION, commission_id)
        return None if doc is None else from_body(doc.body)

    async def get(self, scope: Scope, commission_id: str) -> Commission | None:
        """取委托；没有返回 None。"""
        record = await self.record(scope, commission_id)
        return None if record is None else record.commission

    async def open_commissions(self, scope: Scope) -> list[Commission]:
        """还没收口的委托，按接下的先后。"""
        out: list[Commission] = []
        after: str | None = None
        while True:
            page = await self._storage.documents.query(
                scope, COLLECTION, where={"state": {"$in": _OPEN_STATES}},
                order_by="opened_at", limit=_PAGE, after=after)
            out.extend(from_body(d.body).commission for d in page.items)
            if page.next_after is None:
                return out
            after = page.next_after

    # ---- 写 ----

    async def open(self, scope: Scope, brief: str, *, source_message_id: str) -> Commission:
        """接下一件委托；同一来源消息加同一 brief 再接，返回已有的那件。"""
        source_id = _source_id(source_message_id, brief)
        for _ in range(_RETRIES):
            existing = await self._existing(scope, source_id)
            if existing is not None:
                return existing
            commission_id = "cm_" + str(ULID())
            change = decide_open(commission_id, brief, source_message_id, self._now())
            try:
                async with self._storage.unit_of_work(scope) as uow:
                    await uow.documents.put(scope, COLLECTION, commission_id,
                                            to_body(change.record), label=OWNER_LABEL,
                                            expected_version=None)
                    await uow.documents.put(scope, SOURCE_COLLECTION, source_id,
                                            {"commission_id": commission_id},
                                            label=OWNER_LABEL, expected_version=None)
                    uow.events.append(change.type, change.payload, label=OWNER_LABEL,
                                      commission_id=commission_id)
            except VersionConflict:
                continue  # 并发的另一次先落了：下一轮读到它
            return change.record.commission
        raise VersionConflict(f"开启委托争用过多：{source_id}")

    async def _existing(self, scope: Scope, source_id: str) -> Commission | None:
        """按去重文档找已开的委托。"""
        doc = await self._storage.documents.get(scope, SOURCE_COLLECTION, source_id)
        if doc is None:
            return None
        commission = await self.get(scope, doc.body["commission_id"])
        if commission is None:
            raise NotFoundError(f"去重文档指向不存在的委托 {doc.body['commission_id']}")
        return commission

    async def advance(self, scope: Scope, commission_id: str,
                      step: CommissionStep) -> Commission:
        """往前走一步；带 ``expect_by`` 就约定到点跟进，否则撤掉旧的约定。"""
        if step.expect_by is not None and step.expect_by.tzinfo is None:
            raise ValueError("expect_by 必须带时区")
        now = self._now()

        async def prepare(change: Change) -> None:
            """提交前排定时：宁可多一个陈旧定时（到点无事发生），不能丢跟进。"""
            if step.expect_by is not None:
                await self._scheduler.schedule(
                    scope, key=expect_key(commission_id), at=step.expect_by,
                    topic=EXPECT_TOPIC,
                    payload={"commission_id": commission_id,
                             "revision": change.record.revision,
                             "expect_by": step.expect_by.isoformat()})

        record = await self._mutate(scope, commission_id,
                                    lambda r: decide_advance(r, step, now), prepare)
        await self._sync_after_commit(scope, commission_id)
        return record.commission

    async def block(self, scope: Scope, commission_id: str, blocker: Blocker) -> Commission:
        """标记卡住，并撤掉预期完成的定时。"""
        now = self._now()
        record = await self._mutate(scope, commission_id,
                                    lambda r: decide_block(r, blocker, now))
        await self._sync_after_commit(scope, commission_id)
        return record.commission

    async def close(self, scope: Scope, commission_id: str, outcome: str) -> Commission:
        """收口，并撤掉预期完成的定时。"""
        now = self._now()
        record = await self._mutate(scope, commission_id,
                                    lambda r: decide_close(r, outcome, now))
        await self._sync_after_commit(scope, commission_id)
        return record.commission

    async def reopen(self, scope: Scope, commission_id: str) -> Commission:
        """收口 30 天内重开。"""
        now = self._now()
        record = await self._mutate(scope, commission_id, lambda r: decide_reopen(r, now))
        await self._sync_after_commit(scope, commission_id)
        return record.commission

    async def _sync_after_commit(self, scope: Scope, commission_id: str) -> None:
        """提交之后同步定时；失败只记日志（不含内容），不往外抛（写已经落库）。"""
        try:
            await self._sync_expect_timer(scope, commission_id)
        except Exception as exc:
            log_error(logger, logging.WARNING,
                      "委托 %s 已提交，但同步预期完成的定时失败；提交前已排的定时与 revision "
                      "检查兜底", commission_id, exc=exc)

    async def _sync_expect_timer(self, scope: Scope, commission_id: str) -> None:
        """让预期完成的定时与当前快照一致：该有就排（版本取当前），否则撤。"""
        record = await self.record(scope, commission_id)
        key = expect_key(commission_id)
        step = None if record is None else record.commission.last_step
        if (record is None or step is None or step.expect_by is None
                or record.commission.state in ("closed", "blocked")
                or record.overdue_revision == record.revision):
            await self._scheduler.cancel(scope, key=key)
            return
        await self._scheduler.schedule(
            scope, key=key, at=step.expect_by, topic=EXPECT_TOPIC,
            payload={"commission_id": commission_id, "revision": record.revision,
                     "expect_by": step.expect_by.isoformat()})

    async def _mutate(self, scope: Scope, commission_id: str,
                      decide: Callable[[CommissionRecord], Change],
                      prepare: Callable[[Change], Awaitable[None]] | None = None
                      ) -> CommissionRecord:
        """读快照、决定、带期望版本写快照并追加事件；版本冲突重试。"""
        for _ in range(_RETRIES):
            doc = await self._load(scope, commission_id)
            change = decide(from_body(doc.body))
            if prepare is not None:
                await prepare(change)
            try:
                await self._commit(scope, commission_id, doc, change)
            except VersionConflict:
                continue
            return change.record
        raise VersionConflict(f"委托 {commission_id} 争用过多")

    async def _load(self, scope: Scope, commission_id: str) -> Document:
        """读快照文档；没有（含别的主人的）抛 ``NotFoundError``。"""
        doc = await self._storage.documents.get(scope, COLLECTION, commission_id)
        if doc is None:
            raise NotFoundError(f"没有委托 {commission_id}")
        return doc

    async def _commit(self, scope: Scope, commission_id: str, doc: Document,
                      change: Change) -> None:
        """一个事务：快照与事件同生共死。"""
        async with self._storage.unit_of_work(scope) as uow:
            await uow.documents.put(scope, COLLECTION, commission_id,
                                    to_body(change.record), label=OWNER_LABEL,
                                    expected_version=doc.version)
            uow.events.append(change.type, change.payload, label=OWNER_LABEL,
                              commission_id=commission_id)
