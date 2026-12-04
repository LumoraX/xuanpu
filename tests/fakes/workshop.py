"""工坊的假实现：记下派工，状态由测试经 ``set_state`` 推动；会诊由测试经 ``finish_consult`` 给结论。"""

from __future__ import annotations

from dataclasses import replace
from itertools import count
from typing import TYPE_CHECKING

from server.contexts.workshop.api import (
    ArtisanInfo,
    ConsultId,
    ConsultSpec,
    ConsultStatus,
    JobId,
    JobSpec,
    JobState,
    JobStatus,
)
from server.kernel.errors import ConflictError, NotFoundError
from server.kernel.storage.memory import MemoryStorage
from tests.fakes.docbox import DocBox

if TYPE_CHECKING:
    from collections.abc import Iterable

    from server.kernel.scope import Scope

_TERMINAL = frozenset({"accepted", "failed", "cancelled"})
_TEXT_KINDS = frozenset({"md", "html", "docx"})
"""交得出文字结论的成果种类（裁定 N7-4）。"""
MIN_CONSULT, MAX_CONSULT = 2, 4

RESEARCHER = ArtisanInfo(id="researcher", name="调研匠人", specialty="联网调研", accepts=("md",),
                         produces=("md", "html", "docx", "json"), version="1",
                         tools=("web_search", "web_read"))
"""调研匠人（契约稿第 9.2 节）：名片上声明了联网工具；不进任何默认名册，第一版用例不变。"""


class FakeWorkshop:
    """内存版 ``WorkshopApi``。"""

    def __init__(self, storage: MemoryStorage | None = None, *,
                 artisans: Iterable[ArtisanInfo] = ()) -> None:
        """可共用存储，给定现有的匠人。"""
        storage = storage or MemoryStorage()
        self._specs = DocBox(storage, "workshop_specs")
        self._statuses = DocBox(storage, "workshop_statuses")
        self._consults = DocBox(storage, "workshop_consults")
        self._consult_commissions = DocBox(storage, "workshop_consult_commissions")
        self._artisans = tuple(artisans)
        self._ids = count(1)

    def _card(self, artisan_id: str) -> ArtisanInfo | None:
        """按 id 找名片。"""
        return next((a for a in self._artisans if a.id == artisan_id), None)

    async def dispatch(self, scope: Scope, spec: JobSpec) -> JobId:
        """记下派工，状态 queued、第 1 次尝试；匠人不存在则拒绝；联网工具超出名片抛 ``ValueError``。"""
        card = self._card(spec.artisan_id)
        if card is None:
            raise NotFoundError(f"没有匠人 {spec.artisan_id}")
        if not set(spec.tools) <= set(card.tools):
            raise ValueError(f"匠人 {spec.artisan_id} 的名片上没有这些联网工具")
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

    def _check_consult(self, spec: ConsultSpec) -> None:
        """会诊的匠人：2–4 位、不重复、都认识、都交得出文字结论，否则 ``ValueError``。"""
        ids = spec.artisan_ids
        if not MIN_CONSULT <= len(ids) <= MAX_CONSULT or len(set(ids)) != len(ids):
            raise ValueError("会诊要 2–4 位不重复的匠人")
        for artisan_id in ids:
            card = self._card(artisan_id)
            if card is None:
                raise ValueError(f"没有匠人 {artisan_id}")
            if not _TEXT_KINDS & set(card.produces):
                raise ValueError(f"匠人 {artisan_id} 交不了文字结论，不能会诊")

    async def consult(self, scope: Scope, spec: ConsultSpec) -> ConsultId:
        """开会诊：每位匠人派一件活（联网工具取会诊与名片的交集），状态 running。

        同一委托已有进行中的会诊抛 ``ConflictError``。
        """
        self._check_consult(spec)
        if spec.commission_id is not None:
            running: str | None = await self._consult_commissions.get(scope, spec.commission_id)
            if running is not None:
                raise ConflictError(f"委托 {spec.commission_id} 已有进行中的会诊")
        jobs: list[JobId] = []
        for artisan_id in spec.artisan_ids:
            card = self._card(artisan_id)
            assert card is not None  # _check_consult 已查过
            tools = tuple(t for t in spec.tools if t in card.tools)
            jobs.append(await self.dispatch(scope, JobSpec(
                artisan_id, spec.question, inputs=spec.inputs, commission_id=spec.commission_id,
                matter_id=spec.matter_id, labels=spec.labels, tools=tools)))
        consult_id = ConsultId(f"cns_{next(self._ids)}")
        await self._consults.put(scope, consult_id, (spec.commission_id, ConsultStatus(
            consult_id, "running", tuple(jobs), None, (), (), ())))
        if spec.commission_id is not None:
            await self._consult_commissions.put(scope, spec.commission_id, consult_id)
        return consult_id

    async def _consult_entry(self, scope: Scope, consult_id: ConsultId
                             ) -> tuple[str | None, ConsultStatus]:
        """取（委托 id，会诊状态）；没有抛 ``NotFoundError``。"""
        found: tuple[str | None, ConsultStatus] | None = await self._consults.get(scope, consult_id)
        if found is None:
            raise NotFoundError(f"没有会诊 {consult_id}")
        return found

    async def consult_status(self, scope: Scope, consult_id: ConsultId) -> ConsultStatus:
        """查会诊。"""
        return (await self._consult_entry(scope, consult_id))[1]

    async def finish_consult(self, scope: Scope, consult_id: ConsultId) -> ConsultStatus:
        """测试用：会诊有了结论、列出一条分歧；委托可以再开下一场。"""
        commission_id, current = await self._consult_entry(scope, consult_id)
        done = replace(current, state="concluded", conclusion="比对结论",
                       disagreements=("甲说 A，乙说 B",))
        await self._consults.put(scope, consult_id, (commission_id, done))
        if commission_id is not None:
            await self._consult_commissions.delete(scope, commission_id)
        return done
