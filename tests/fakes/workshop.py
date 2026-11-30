"""工坊的假实现：记下派工，状态由测试经 ``set_state`` 推动。"""

from __future__ import annotations

from dataclasses import replace
from itertools import count
from typing import TYPE_CHECKING

from server.contexts.workshop.api import ArtisanInfo, JobId, JobSpec, JobState, JobStatus
from server.kernel.errors import ConflictError, NotFoundError
from server.kernel.storage.memory import MemoryStorage
from tests.fakes.docbox import DocBox

if TYPE_CHECKING:
    from collections.abc import Iterable

    from server.kernel.scope import Scope

_TERMINAL = frozenset({"accepted", "failed", "cancelled"})


class FakeWorkshop:
    """内存版 ``WorkshopApi``。"""

    def __init__(self, storage: MemoryStorage | None = None, *,
                 artisans: Iterable[ArtisanInfo] = ()) -> None:
        """可共用存储，给定现有的匠人。"""
        storage = storage or MemoryStorage()
        self._specs = DocBox(storage, "workshop_specs")
        self._statuses = DocBox(storage, "workshop_statuses")
        self._artisans = tuple(artisans)
        self._ids = count(1)

    async def dispatch(self, scope: Scope, spec: JobSpec) -> JobId:
        """记下派工，状态 queued、第 1 次尝试；匠人不存在则拒绝。"""
        if all(a.id != spec.artisan_id for a in self._artisans):
            raise NotFoundError(f"没有匠人 {spec.artisan_id}")
        job_id = JobId(f"job_{next(self._ids)}")
        await self._specs.put(scope, job_id, spec)
        await self._statuses.put(scope, job_id, JobStatus(job_id, "queued", 1, (), None))
        return job_id

    async def status(self, scope: Scope, job_id: JobId) -> JobStatus:
        """查状态。"""
        found: JobStatus | None = await self._statuses.get(scope, job_id)
        if found is None:
            raise NotFoundError(f"没有派工 {job_id}")
        return found

    async def spec_of(self, scope: Scope, job_id: JobId) -> JobSpec:
        """测试用：取当初派出去的 ``JobSpec``。"""
        found: JobSpec | None = await self._specs.get(scope, job_id)
        if found is None:
            raise NotFoundError(f"没有派工 {job_id}")
        return found

    async def set_state(self, scope: Scope, job_id: JobId, state: JobState, *,
                        attempt: int | None = None, artifact_ids: tuple[str, ...] = (),
                        blocker: str | None = None) -> JobStatus:
        """测试用：推动状态转换。"""
        current = await self.status(scope, job_id)
        updated = replace(current, state=state, attempt=attempt or current.attempt,
                          artifact_ids=artifact_ids or current.artifact_ids, blocker=blocker)
        await self._statuses.put(scope, job_id, updated)
        return updated

    async def cancel(self, scope: Scope, job_id: JobId) -> None:
        """取消；已到终态的不能再取消。"""
        current = await self.status(scope, job_id)
        if current.state in _TERMINAL:
            raise ConflictError(f"派工 {job_id} 已是 {current.state}，不能取消")
        await self.set_state(scope, job_id, "cancelled")

    async def artisans(self, scope: Scope) -> list[ArtisanInfo]:
        """现有的匠人（对所有主人一样）。"""
        return list(self._artisans)
