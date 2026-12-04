"""进程内的派工调度器：按主人排队、并行上限、接力等待、取消、重启续跑。

只在 ``serve()`` 挂着（或测试的 ``run_until_idle`` 里）时才真正开跑：没人值守时 ``kick``
是空操作，派工停在 ``queued``，等工作者起来由 ``recover_all`` 接上（裁定 B）。
同一主人的调度经一把锁串行，所以不会把同一件活起两遍，也不会超过并行上限。
"""

from __future__ import annotations

import asyncio
import contextlib
import functools
import logging
from datetime import timedelta
from typing import TYPE_CHECKING, Literal

from server.contexts.workshop.adapters.jobs import JobDocuments
from server.contexts.workshop.application.execution import (
    RUNNER_ACTOR,
    Deps,
    Execution,
    Gone,
    fail_for_upstream,
    save,
)
from server.contexts.workshop.domain.job import requeue_after_crash
from server.kernel.errors import ConflictError
from server.kernel.scope import OwnerInactive

if TYPE_CHECKING:
    from collections.abc import AsyncIterator, Callable
    from datetime import datetime

    from server.contexts.vault.api import VaultApi, VaultArtifacts
    from server.contexts.workshop.api import JobId
    from server.contexts.workshop.application.ports import ArtisanRoster, JobExecutor
    from server.contexts.workshop.domain.job import Job
    from server.kernel.scope import OwnerId, Scope, ScopeIssuer
    from server.kernel.storage.ports import Document, Storage

logger = logging.getLogger(__name__)

_JOBS = JobDocuments()
_CANCEL_WAIT = 10.0
"""取消一件在跑的活时最多等它收尾（关沙盒）的秒数。"""

_SWEEP_DAYS = 30
"""启动清扫回看多少天内到终态的派工。"""

_Key = tuple["OwnerId", "JobId"]
Readiness = Literal["ready", "wait", "failed"]


class JobRunner:
    """派工调度器：每件在跑的活是一个 asyncio 任务。"""

    def __init__(self, storage: Storage, issuer: ScopeIssuer, vault: VaultApi,
                 artifacts: VaultArtifacts, executor: JobExecutor,
                 clock: Callable[[], datetime], *, max_parallel: int, max_seconds: float,
                 max_bytes: int, roster: ArtisanRoster | None = None) -> None:
        """注入存储、签发器、资料库、执行器、时钟与上限；名册给验收看名片（第 3 波）。"""
        if max_parallel < 1:
            raise ValueError("max_parallel 至少为 1")
        self._storage = storage
        self._issuer = issuer
        self._deps = Deps(storage, vault, artifacts, executor, clock, max_seconds, max_bytes,
                          roster)
        self._max_parallel = max_parallel
        self._tasks: dict[_Key, asyncio.Task[None]] = {}
        self._kicks: set[asyncio.Task[None]] = set()
        self._locks: dict[OwnerId, asyncio.Lock] = {}
        self._job_locks: dict[_Key, tuple[asyncio.Lock, int]] = {}
        self._stuck: set[_Key] = set()
        """本进程里执行出了意外、又没能写成 failed 的活：不再调度，等重启恢复。"""
        self._active = 0

    # ---- 对外 ----

    def kick(self, owner_id: OwnerId) -> None:
        """排一次这位主人的调度，不等；没人值守时什么都不做。"""
        if self._active == 0:
            return
        task = asyncio.get_running_loop().create_task(self._schedule(owner_id))
        self._kicks.add(task)
        task.add_done_callback(self._kick_done)

    async def run_until_idle(self, owner_id: OwnerId) -> None:
        """调度并等到这位主人没有可跑的活（测试与契约用）。"""
        self._active += 1
        try:
            while True:
                await self._schedule(owner_id)
                mine = [t for (o, _), t in self._tasks.items() if o == owner_id]
                if not mine:
                    return
                await asyncio.wait(mine)
        finally:
            await self._leave()

    async def recover_all(self) -> None:
        """启动时：每位主人干到一半（running / accepting）的活重排，次数加一，再 ``kick``。"""
        async for owner_id in self._storage.owners():
            try:
                scope = await self._issuer.system(owner_id, actor_id=RUNNER_ACTOR)
            except OwnerInactive:
                logger.warning("主人 %s 不是 active，跳过派工恢复", owner_id)
                continue
            for job, doc in await _JOBS.in_states(self._storage.documents, scope,
                                                  ("running", "accepting")):
                if (owner_id, job.id) not in self._tasks:
                    await self._requeue(scope, job, doc)
            await self._sweep(scope)
            self.kick(owner_id)

    async def _sweep(self, scope: Scope) -> None:
        """清扫：最近 ``_SWEEP_DAYS`` 天里变成 cancelled / failed 的派工若还留着成果，丢掉。

        补「别的进程取消、本进程死在提交段」之类留下的孤儿成果；丢弃是幂等的，没成果就是空操作。
        只看最近的，免得每次启动把全部历史派工过一遍。
        """
        since = (self._deps.clock() - timedelta(days=_SWEEP_DAYS)).isoformat()
        where = {"state": {"$in": ["cancelled", "failed"]}, "updated_at": {"$gte": since}}
        for job, _ in await _JOBS.find(self._storage.documents, scope, where=where):
            try:
                dropped = await self._deps.artifacts.discard_job_artifacts(scope, job.id)
            except Exception:
                logger.exception("清扫派工 %s 的成果失败", job.id)
                continue
            if dropped:
                logger.warning("清扫：没成的派工 %s 留有 %s 个成果文件，已丢掉", job.id, dropped)

    async def cancel(self, owner_id: OwnerId, job_id: JobId) -> None:
        """关掉进程内这件活的任务（等它收尾，至多 ``_CANCEL_WAIT`` 秒），再排一次调度。"""
        task = self._tasks.get((owner_id, job_id))
        if task is not None and not task.done():
            task.cancel()
            done, _ = await asyncio.wait({task}, timeout=_CANCEL_WAIT)
            if not done:
                logger.error("派工 %s 取消后 %s 秒仍未收尾", job_id, _CANCEL_WAIT)
        # 兜底：进程死在存完成果、改 accepted 之前，又在恢复前被取消的，成果在这里丢掉。
        # cancelled 已经写下，这里失败不能再让取消报错：记日志，留给重启时的清扫。
        try:
            scope = await self._issuer.system(owner_id, actor_id=RUNNER_ACTOR)
            dropped = await self._deps.artifacts.discard_job_artifacts(scope, job_id)
        except Exception:
            logger.exception("取消后丢弃派工 %s 的成果失败，留给重启时清扫", job_id)
        else:
            if dropped:
                logger.warning("取消的派工 %s 留有 %s 个成果文件，已丢掉", job_id, dropped)
        self.kick(owner_id)

    @contextlib.asynccontextmanager
    async def guard(self, owner_id: OwnerId, job_id: JobId) -> AsyncIterator[None]:
        """这件派工的提交锁：执行的「存成果 → 改 accepted」与取消的「读 → 写 cancelled」互斥。

        只在本进程内有效；别的进程抢先写的终态由版本号兜住（见 ``Execution._commit``）。
        锁按引用计数登记，没人用了就拿掉，不随派工数增长。
        **不可重入**：拿着锁的提交段里不能为同一件派工调 ``cancel``（会自己等自己，死锁）。
        """
        key = (owner_id, job_id)
        lock, users = self._job_locks.get(key, (asyncio.Lock(), 0))
        self._job_locks[key] = (lock, users + 1)
        try:
            async with lock:
                yield
        finally:
            lock, users = self._job_locks[key]
            if users == 1:
                del self._job_locks[key]
            else:
                self._job_locks[key] = (lock, users - 1)

    async def serve(self) -> None:
        """工作者：先恢复，再挂着按 ``kick`` 调度；被取消时关掉全部在跑的活。"""
        self._active += 1
        try:
            await self.recover_all()
            await asyncio.Event().wait()
        finally:
            await self._leave()

    # ---- 内部 ----

    async def _leave(self) -> None:
        """退出值守；最后一个值守者走时关掉全部任务并等它们收尾。"""
        self._active -= 1
        if self._active:
            return
        pending = [*self._tasks.values(), *self._kicks]
        for task in pending:
            task.cancel()
        if pending:
            await asyncio.gather(*pending, return_exceptions=True)

    def _kick_done(self, task: asyncio.Task[None]) -> None:
        """一次调度结束：出错记日志（不吞）。"""
        self._kicks.discard(task)
        if not task.cancelled() and task.exception() is not None:
            logger.error("派工调度出错", exc_info=task.exception())

    def _lock(self, owner_id: OwnerId) -> asyncio.Lock:
        """这位主人的调度锁。"""
        return self._locks.setdefault(owner_id, asyncio.Lock())

    async def _schedule(self, owner_id: OwnerId) -> None:
        """按 ``created_at`` 看排着的活：上游没成的判失败，能跑的在上限内开跑。"""
        async with self._lock(owner_id):
            try:
                scope = await self._issuer.system(owner_id, actor_id=RUNNER_ACTOR)
            except OwnerInactive:
                logger.warning("主人 %s 不是 active，本轮不调度", owner_id)
                return
            busy = sum(1 for o, _ in self._tasks if o == owner_id)
            for job, doc in await _JOBS.in_states(self._storage.documents, scope, ("queued",)):
                if (owner_id, job.id) in self._tasks or (owner_id, job.id) in self._stuck:
                    continue
                ready = await self._relay_ready(scope, job, doc)
                if ready == "ready" and busy < self._max_parallel:
                    self._spawn(owner_id, scope, job.id)
                    busy += 1

    async def _relay_ready(self, scope: Scope, job: Job, doc: Document) -> Readiness:
        """上游全 accepted 才能跑；有上游失败、取消或不在了，下游就地判 failed。"""
        waiting = False
        for upstream in job.relay_from:
            found = await _JOBS.get(self._storage.documents, scope, upstream)
            if found is None or found[0].state in ("failed", "cancelled"):
                state = "不在了" if found is None else found[0].state
                artisan = None if found is None else found[0].artisan_id
                await fail_for_upstream(self._deps, scope, job, doc, upstream, artisan, state)
                return "failed"
            waiting = waiting or found[0].state != "accepted"
        return "wait" if waiting else "ready"

    def _spawn(self, owner_id: OwnerId, scope: Scope, job_id: JobId) -> None:
        """为一件活起任务；结束时从表里拿掉并再排一次调度。"""
        key = (owner_id, job_id)
        task = asyncio.get_running_loop().create_task(
            self._run_job(key, scope), name=f"workshop-job-{job_id}")
        self._tasks[key] = task

        def finished(t: asyncio.Task[None]) -> None:
            """任务结束。"""
            if self._tasks.get(key) is t:
                del self._tasks[key]
            self.kick(owner_id)

        task.add_done_callback(finished)

    async def _run_job(self, key: _Key, scope: Scope) -> None:
        """跑一件活；只跑还在 queued 的。连 failed 都没写成的意外记日志、不再调度，留给重启。"""
        try:
            found = await _JOBS.get(self._storage.documents, scope, key[1])
            if found is None or found[0].state != "queued":
                return
            guard = functools.partial(self.guard, key[0], key[1])
            await Execution(self._deps, scope, found[0], found[1], guard).run()
        except Exception:
            logger.exception("派工 %s 执行出错且没能写成 failed，等重启恢复", key[1])
            self._stuck.add(key)

    async def _requeue(self, scope: Scope, job: Job, doc: Document) -> None:
        """把一件干到一半的活重排；已被别人改过就不动它。

        重排前先丢掉上次尝试已存下的成果（进程可能死在提交段中间）：不丢的话，同名成果存回的是
        上次的字节（与这次验收过的不同），不同名的成了孤儿。丢也失败就不重排、记日志，
        派工留在原状态，下次启动恢复时再丢再排。
        """
        try:
            dropped = await self._deps.artifacts.discard_job_artifacts(scope, job.id)
        except Exception:
            logger.exception("恢复派工 %s 时丢弃上次的成果失败，这次不重排，等下次恢复", job.id)
            return
        if dropped:
            logger.warning("恢复派工 %s：丢掉上次尝试存下的 %s 个成果文件", job.id, dropped)
        try:
            await save(self._deps, scope, doc, requeue_after_crash(job, at=self._deps.clock()))
        except Gone:
            logger.info("派工 %s 已到终态，不用重排", job.id)
        except ConflictError:
            logger.warning("派工 %s 恢复时被并发修改，这次不重排", job.id)
