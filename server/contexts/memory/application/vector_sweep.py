"""建语义索引的定时工作（N5 设计稿 5.5「定时工作」「回填」「换模型」「上限」）。

每位主人一个定时器键 ``memory.vector_sweep``：每轮先比模型，取至多 ``batches_per_run`` 批、每批 64 条
脏标记向量化（用途 ``INDEXING``）、存进索引后标 ``indexed``；还有脏的 60 秒后再排一轮。

- 没有可用的向量模型 → ``unavailable``；预算不放行或闸门按快到上限拒 → ``budget``；服务商不可用 →
  本轮停；这三种都 6 小时后再排。索引满了（``QuotaExceededError``）→ ``full``：拒、不淘汰，已有的向量
  留着；合格断言降到上限的 95% 以下时自动恢复。每次失败记一条 WARNING（只含主人 id 哈希与错误码）并写进
  ``last_error``，不吞。
- 换模型：全部标记改成脏的、删掉旧模型的向量，``building`` 期间 ``semantic_mode`` 是 ``text``。
- 回填：段生效后给还没有状态的主人分页标脏（每页一个事务），按主人错开起排。
- 对账（每天主人当地 03:30）：缺标记、正文变了的补成脏的；标记指向已不在用的删向量与标记。
"""

from __future__ import annotations

import logging
from dataclasses import replace
from datetime import datetime, time, timedelta
from typing import TYPE_CHECKING
from zoneinfo import ZoneInfo

from server.contexts.memory.adapters.documents import ASSERTIONS, MemoryDocuments
from server.contexts.memory.adapters.index import NS_ASSERTION
from server.contexts.memory.adapters.map_docs import VectorState
from server.contexts.memory.application.semantic import owner_tag
from server.contexts.memory.application.vector_marks import eligible, text_sha
from server.contexts.memory.domain.model import assertion_from
from server.kernel.errors import PlatformError, QuotaExceededError
from server.kernel.models.call_parts import ModelCallDenied
from server.kernel.models.ports import BudgetExceeded, EmbeddingUnavailable, UsagePurpose
from server.kernel.scope import Label
from server.kernel.storage.ports import VersionConflict

if TYPE_CHECKING:
    from server.contexts.memory.adapters.map_docs import MapDocs, VectorMark
    from server.contexts.memory.application import Clock, Provider
    from server.contexts.memory.application.semantic import VectorDeps
    from server.contexts.memory.application.vector_marks import AssertionVectors
    from server.kernel.models.ports import Vector
    from server.kernel.owner.ports import OwnerProfiles
    from server.kernel.scope import Scope
    from server.kernel.storage.ports import Storage
    from server.kernel.workflow.ports import Scheduler

logger = logging.getLogger(__name__)

__all__ = ["RECONCILE_TOPIC", "SWEEP_TOPIC", "VectorSweep"]

SWEEP_TOPIC = "memory.vector_sweep"
RECONCILE_TOPIC = "memory.vector_reconcile"
FIRST_DELAY = timedelta(seconds=30)
NEXT_DELAY = timedelta(seconds=60)
RETRY_DELAY = timedelta(hours=6)
BATCH = 64
PAGE = 500
RESUME = 0.95
"""满了之后合格断言降到上限的这一比例以下才恢复。"""
RECONCILE_AT = time(3, 30)


class VectorSweep:
    """建索引、回填、对账与换模型。"""

    def __init__(self, *, storage: Provider[Storage], vectors: AssertionVectors, maps: MapDocs,
                 deps: VectorDeps, scheduler: Provider[Scheduler], clock: Clock,
                 profiles: Provider[OwnerProfiles] | None = None) -> None:
        """注入存储、向量标记钩子、投影文档、向量端口、定时器、时钟与主人资料（取时区）。"""
        self._storage = storage
        self._vectors = vectors
        self._maps = maps
        self._deps = deps
        self._scheduler = scheduler
        self._clock = clock
        self._profiles = profiles
        self._docs = MemoryDocuments()

    # ---- 排定时 ----

    async def ensure(self, scope: Scope, *, delay: timedelta = FIRST_DELAY) -> None:
        """没有在排的建索引定时就排一个。"""
        pending = await self._scheduler().pending(scope, topic=SWEEP_TOPIC)
        if not pending:
            await self._later(scope, delay)

    async def nudge(self, scope: Scope) -> None:
        """账本变了：满了的（可能刚忘掉、撤回了一些）短延迟重排，等不到 6 小时；其余同 ``ensure``。"""
        state = await self._maps.state(self._storage().documents, scope)
        if state is not None and state.status == "full":
            await self._later(scope, FIRST_DELAY)
            return
        await self.ensure(scope)

    async def _later(self, scope: Scope, delay: timedelta) -> None:
        """``delay`` 之后再跑一轮（同一个键：改期）。"""
        await self._scheduler().schedule(scope, key=SWEEP_TOPIC, at=self._clock() + delay,
                                         topic=SWEEP_TOPIC, payload={})

    async def schedule_reconcile(self, scope: Scope) -> None:
        """排下一次对账：主人当地的 03:30。"""
        zone = "UTC" if self._profiles is None else (await self._profiles().profile(scope)).timezone
        local = self._clock().astimezone(ZoneInfo(zone))
        at = datetime.combine(local.date(), RECONCILE_AT, tzinfo=local.tzinfo)
        if at <= local:
            at += timedelta(days=1)
        await self._scheduler().schedule(scope, key=RECONCILE_TOPIC, at=at,
                                         topic=RECONCILE_TOPIC, payload={})

    # ---- 状态 ----

    async def _put_state(self, scope: Scope, state: VectorState) -> None:
        """写状态（一个小事务）。"""
        async with self._storage().unit_of_work(scope) as uow:
            await self._maps.put_state(uow, scope, replace(state, updated_at=self._clock()),
                                       Label(scope.compartment, "owner"))

    async def _fail(self, scope: Scope, state: VectorState, status: str | None,
                    code: str) -> None:
        """记一次失败：WARNING、``last_error``、6 小时后再排。"""
        logger.warning("建语义索引这轮停下：owner=%s code=%s", owner_tag(scope.owner_id), code)
        await self._put_state(scope, replace(
            state, status=state.status if status is None else status,  # type: ignore[arg-type]
            last_error=code))
        await self._later(scope, RETRY_DELAY)

    async def _marks(self, scope: Scope, where: dict[str, object] | None = None,
                     limit: int | None = None) -> list[VectorMark]:
        """翻页取标记（``limit`` 给了就只取这么多）。"""
        out: list[VectorMark] = []
        after: str | None = None
        while True:
            page, after = await self._maps.marks(self._storage().documents, scope, where=where,
                                                 limit=PAGE if limit is None else limit,
                                                 after=after)
            out.extend(page)
            if after is None or limit is not None:
                return out

    # ---- 回填与对账 ----

    async def backfill(self, scope: Scope, *, delay: timedelta = FIRST_DELAY) -> bool:
        """还没有状态的主人：分页给全部合格断言标脏，状态 ``building``，排上定时；有状态的不动。"""
        if await self._maps.state(self._storage().documents, scope) is not None:
            return False
        await self._remark_all(scope)
        await self._put_state(scope, VectorState(model=None, status="building", eligible=0,
                                                 indexed=0, cursor=None, last_error=None,
                                                 updated_at=self._clock()))
        await self.ensure(scope, delay=delay)
        await self.schedule_reconcile(scope)
        return True

    async def _remark_all(self, scope: Scope) -> None:
        """翻一遍在用断言，缺标记、正文变了的标脏（每页一个事务）。"""
        storage = self._storage()
        after: str | None = None
        while True:
            page = await storage.documents.query(scope, ASSERTIONS, where={"state": "active"},
                                                 limit=PAGE, after=after)
            async with storage.unit_of_work(scope) as uow:
                for doc in page.items:
                    rec = assertion_from(doc.id, doc.body, doc.label)
                    await self._vectors.assertion_changed(uow, scope, rec, rec)
            if page.next_after is None:
                return
            after = page.next_after

    async def reconcile(self, scope: Scope) -> None:
        """每日对账：补脏的、删残留的，然后排建索引与下一次对账。"""
        await self._remark_all(scope)
        storage = self._storage()
        for mark in await self._marks(scope):
            found = await self._docs.assertion(storage.documents, scope, mark.id)
            if found is None or not eligible(found[0]):
                async with storage.unit_of_work(scope) as uow:
                    await self._vectors.drop(uow, scope, mark.id)
        await self.ensure(scope)
        await self.schedule_reconcile(scope)

    # ---- 一轮 ----

    async def _prepare(self, scope: Scope, model: str) -> VectorState:
        """取状态；模型变了就把全部标记改脏、删旧向量，状态 ``building``。"""
        state = await self._maps.state(self._storage().documents, scope)
        if state is None:
            state = VectorState(model=model, status="building", eligible=0, indexed=0,
                                cursor=None, last_error=None, updated_at=self._clock())
            await self._put_state(scope, state)
            return state
        if state.model == model:
            return state
        if state.model is not None:
            await self._switch_model(scope, model)
        state = replace(state, model=model, status="building", indexed=0)
        await self._put_state(scope, state)
        return state

    async def _switch_model(self, scope: Scope, model: str) -> None:
        """换了模型：按页（每页一个事务）删旧向量、把标记改脏。"""
        storage = self._storage()
        after: str | None = None
        while True:
            page, after = await self._maps.marks(storage.documents, scope, limit=PAGE, after=after)
            async with storage.unit_of_work(scope) as uow:
                for mark in page:
                    await self._deps.index().delete(scope, NS_ASSERTION, mark.id)
                    await self._maps.put_mark(uow, scope, replace(mark, state="dirty",
                                                                  model=model))
            if after is None:
                return

    async def run(self, scope: Scope) -> None:
        """跑一轮（见模块说明）。"""
        model = await self._deps.embedder().model(scope)
        state = await self._maps.state(self._storage().documents, scope)
        blank = VectorState(model=None, status="building", eligible=0, indexed=0, cursor=None,
                            last_error=None, updated_at=self._clock())
        if model is None:
            await self._fail(scope, state or blank, "unavailable", "embedding_unavailable")
            return
        state = await self._prepare(scope, model)
        eligible_n = len(await self._marks(scope))
        if state.status == "full" and eligible_n >= RESUME * self._deps.max_rows:
            await self._later(scope, RETRY_DELAY)
            return
        for _ in range(self._deps.batches_per_run):
            batch = await self._marks(scope, {"state": "dirty"}, limit=BATCH)
            if not batch:
                break
            failure = await self._index_batch(scope, model, batch)
            if failure is not None:
                await self._fail(scope, state, *failure)
                return
        remaining = bool(await self._marks(scope, {"state": "dirty"}, limit=1))
        indexed = await self._deps.index().count(scope, NS_ASSERTION)
        await self._put_state(scope, replace(
            state, status="building" if remaining else "ready", eligible=eligible_n,
            indexed=indexed, last_error=None))
        if remaining:
            await self._later(scope, NEXT_DELAY)

    async def _index_batch(self, scope: Scope, model: str,
                           batch: list[VectorMark]) -> tuple[str | None, str] | None:
        """向量化一批并存进索引；失败交回（新状态，错误码）。"""
        todo = await self._collect(scope, batch)
        if not todo:
            return None
        try:
            vectors = await self._deps.embedder().embed(scope, [t for _, t in todo],
                                                        purpose=UsagePurpose.INDEXING)
        except EmbeddingUnavailable:
            return "unavailable", "embedding_unavailable"
        except (BudgetExceeded, ModelCallDenied) as exc:
            return "budget", exc.code
        except PlatformError as exc:
            return None, exc.code
        return await self._store(scope, model, todo, vectors)

    async def _collect(self, scope: Scope, batch: list[VectorMark]) -> list[tuple[VectorMark, str]]:
        """一批里要向量化的（正文现算）：不在用或不合格的删掉；标记里的正文哈希过时的就地改成现在的
        （不然存的时候永远对不上，同一批每轮白算一遍）。"""
        todo: list[tuple[VectorMark, str]] = []
        async with self._storage().unit_of_work(scope) as uow:
            for mark in batch:
                found = await self._docs.assertion(uow.documents, scope, mark.id)
                if found is None or not eligible(found[0]):
                    await self._vectors.drop(uow, scope, mark.id)
                    continue
                text = await self._vectors.text_of(uow.documents, scope, found[0])
                if mark.text_sha != text_sha(text):
                    mark = replace(mark, text_sha=text_sha(text),
                                   revision_id=found[0].current.id)
                    await self._maps.put_mark(uow, scope, mark)
                todo.append((mark, text))
        return todo

    async def _store(self, scope: Scope, model: str, todo: list[tuple[VectorMark, str]],
                     vectors: list[Vector]) -> tuple[str | None, str] | None:
        """按读到的标记版本先改标记、再存向量（同一个事务）；满了交回 full。"""
        try:
            async with self._storage().unit_of_work(scope) as uow:
                for (mark, text), vector in zip(todo, vectors, strict=True):
                    marked = await self._maps.mark_versioned(uow.documents, scope, mark.id)
                    if marked is None or marked[0].text_sha != text_sha(text):
                        continue  # 这期间被忘掉或又改了：不存，下一批再算
                    current, version = marked
                    # 期间被删、被改就版本冲突、整批回滚：忘掉不会被这一轮复活
                    await self._maps.put_mark(uow, scope, replace(current, state="indexed",
                                                                  model=model),
                                              expected_version=version)
                    await self._deps.index().upsert(scope, NS_ASSERTION, mark.id, vector,
                                                    model=model, label=mark.label)
        except QuotaExceededError as exc:
            return "full", exc.code
        except VersionConflict:
            # 与忘掉、改正并发：整批回滚，脏标记留着下一轮再算（没有任何东西写进去）
            logger.info("建语义索引这批与改动并发，下一轮再算：owner=%s",
                        owner_tag(scope.owner_id))
        return None
