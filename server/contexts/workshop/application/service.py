"""工坊服务：``WorkshopApi`` 的真实现——派工、查状态、取消、名册，外加按委托或状态列派工。"""

from __future__ import annotations

from typing import TYPE_CHECKING, Any

from ulid import ULID

from server.contexts.workshop.adapters.jobs import JobDocuments
from server.contexts.workshop.api import JobId
from server.contexts.workshop.application.consult import (
    consult_status,
    consult_view,
    start_consult,
)
from server.contexts.workshop.domain.errors import WorkshopRequestError
from server.contexts.workshop.domain.job import TERMINAL, Job, transition
from server.contexts.workshop.domain.labels import strictest
from server.contexts.workshop.events import JobCancelled
from server.kernel.errors import ConflictError, InvalidRequestError, NotFoundError
from server.kernel.storage.ports import VersionConflict

if TYPE_CHECKING:
    from collections.abc import Callable
    from datetime import datetime

    from server.contexts.vault.api import VaultApi, VaultArtifacts
    from server.contexts.workshop.api import (
        ArtisanInfo,
        ConsultId,
        ConsultSpec,
        ConsultStatus,
        JobSpec,
        JobState,
        JobStatus,
    )
    from server.contexts.workshop.application.ports import ArtisanRoster
    from server.contexts.workshop.application.runner import JobRunner
    from server.contexts.workshop.domain.job import ConsultRole
    from server.kernel.scope import Label, Scope
    from server.kernel.storage.ports import Storage

_JOBS = JobDocuments()
_RETRIES = 3


class WorkshopService:
    """真工坊：派工写成文档交调度器跑；取消先写状态再关进程内的任务。"""

    def __init__(self, storage: Storage, vault: VaultApi, artifacts: VaultArtifacts,
                 roster: ArtisanRoster, runner: JobRunner,
                 clock: Callable[[], datetime], *, research: bool = False,
                 consult_max: int = 4) -> None:
        """注入存储、资料库、名册、调度器与时钟。

        ``research`` 是 ``v2.research`` 段是否生效（联网工具与会诊只在生效时可用）；``consult_max``
        是一次会诊至多几位匠人（配置 ``consult_max_artisans``）。
        """
        self._research = research
        self._consult_max = consult_max
        self._storage = storage
        self._vault = vault
        self._artifacts = artifacts
        self._roster = roster
        self._runner = runner
        self._clock = clock

    async def artisans(self, scope: Scope) -> list[ArtisanInfo]:
        """现有的匠人。"""
        return self._roster.artisans()

    async def dispatch(self, scope: Scope, spec: JobSpec) -> JobId:
        """派一件活：校验匠人、成果种类、联网工具、输入与上游，写 queued 第 1 次，排一次调度。不发事件。

        Raises:
            WorkshopRequestError: 带了联网工具而 ``v2.research`` 段没生效，或不是名片 ``tools`` 的子集。
        """
        artisan = self.card(spec.artisan_id)
        unknown = [k for k in spec.expected if k not in artisan.produces]
        if unknown:
            raise InvalidRequestError(f"匠人 {artisan.id} 不产出：{'、'.join(unknown)}")
        self.check_tools(artisan, spec.tools)
        job, label = await self.new_job(scope, spec)
        await _JOBS.write(self._storage, scope, job, label=label, expected_version=None)
        self._runner.kick(scope.owner_id)
        return job.id

    @property
    def research(self) -> bool:
        """``v2.research`` 段是否生效。"""
        return self._research

    @property
    def consult_max(self) -> int:
        """一次会诊至多几位匠人。"""
        return self._consult_max

    @property
    def storage(self) -> Storage:
        """工坊用的存储（会诊协调者与本服务写同一个库）。"""
        return self._storage

    def kick(self, scope: Scope) -> None:
        """排一次这位主人的调度（会诊在自己的事务里写完派工之后调）。"""
        self._runner.kick(scope.owner_id)

    def card(self, artisan_id: str) -> ArtisanInfo:
        """一位匠人的名片；不在名册里抛 ``NotFoundError``。"""
        artisan = next((a for a in self._roster.artisans() if a.id == artisan_id), None)
        if artisan is None:
            raise NotFoundError(f"没有匠人 {artisan_id}")
        return artisan

    def check_tools(self, artisan: ArtisanInfo, tools: tuple[str, ...]) -> None:
        """联网工具：段不生效时一件都不给；生效时只能是名片 ``tools`` 的子集。"""
        if not tools:
            return
        if not self._research:
            raise WorkshopRequestError("联网工具没有打开（v2.research）")
        extra = [t for t in tools if t not in artisan.tools]
        if extra:
            raise WorkshopRequestError(f"匠人 {artisan.id} 的名片上没有：{'、'.join(extra)}")

    async def new_job(self, scope: Scope, spec: JobSpec, *, consult_id: str | None = None,
                      consult_role: ConsultRole | None = None) -> tuple[Job, Label]:
        """按交代造一件 queued 第 1 次的派工与它的标签（校验输入与上游）；不写库。"""
        labels = await self._input_labels(scope, spec)
        now = self._clock()
        job = Job(
            id=JobId(f"job_{ULID()}"), artisan_id=spec.artisan_id, brief=spec.brief,
            inputs=spec.inputs, relay_from=spec.relay_from, commission_id=spec.commission_id,
            matter_id=spec.matter_id, expected=spec.expected,
            required_sections=spec.required_sections, state="queued", attempt=1, rejections=0,
            artifacts=(), blocker=None, reason_code=None, feedback=None, created_at=now,
            updated_at=now, tools=spec.tools, consult_id=consult_id, consult_role=consult_role)
        return job, strictest(labels, compartment=scope.compartment)

    async def _input_labels(self, scope: Scope, spec: JobSpec) -> list[Label]:
        """交代本身、输入文件与上游派工的标签。

        交代的标签（``JobSpec.labels``）照实并进来：外来的交代派出去，派工文档就标外部，成果
        随之不低于外部（见 ``domain/labels.artifact_label``）。

        Raises:
            InvalidRequestError: 交代的标签不在本隔间（调用方给错了，不能把别的隔间的东西带进来）。
            NotFoundError: 文件不在、已删，或上游不是本主人的。
        """
        if any(label.compartment != scope.compartment for label in spec.labels):
            raise InvalidRequestError("交代的标签不在本隔间")
        labels: list[Label] = list(spec.labels)
        for file_id in spec.inputs:
            info = await self._artifacts.info(scope, file_id)
            if info.deleted_at is not None:
                raise NotFoundError(f"没有文件 {file_id}")
            labels.append(info.label)
        for upstream in spec.relay_from:
            found = await _JOBS.get(self._storage.documents, scope, upstream)
            if found is None:
                raise NotFoundError(f"没有派工 {upstream}")
            labels.append(found[1].label)
        if any(label.compartment != scope.compartment for label in labels):
            raise NotFoundError("输入不在本隔间")  # 别的隔间的东西当作看不见
        return labels

    async def consult(self, scope: Scope, spec: ConsultSpec) -> ConsultId:
        """开一场会诊（第 3 波 N7）；规则见 ``application/consult.py``。"""
        return await start_consult(self, scope, spec, self._clock)

    async def consult_status(self, scope: Scope, consult_id: ConsultId) -> ConsultStatus:
        """查一场会诊；没有（或属于别的主人）抛 ``NotFoundError``。"""
        return await consult_status(self, scope, consult_id)

    async def consult_view(self, scope: Scope, consult_id: str) -> dict[str, Any]:
        """会诊的 HTTP 视图（``ConsultViews``）。"""
        return await consult_view(self, scope, consult_id)

    async def status(self, scope: Scope, job_id: JobId) -> JobStatus:
        """查一件活的状态；别的主人的当作不存在。"""
        found = await _JOBS.get(self._storage.documents, scope, job_id)
        if found is None:
            raise NotFoundError(f"没有派工 {job_id}")
        return found[0].status()

    async def cancel(self, scope: Scope, job_id: JobId) -> None:
        """取消：终态抛 ``ConflictError``；先写 cancelled 并发 ``JobCancelled``，再关任务。"""
        for _ in range(_RETRIES):
            # 与执行的提交段互斥：不会落在「成果已存、还没改 accepted」的中间
            async with self._runner.guard(scope.owner_id, job_id):
                written = await self._write_cancelled(scope, job_id)
            if written:
                await self._runner.cancel(scope.owner_id, job_id)
                return
        raise ConflictError(f"派工 {job_id} 正被频繁修改，请重试")

    async def _write_cancelled(self, scope: Scope, job_id: JobId) -> bool:
        """读派工、写 cancelled 并发 ``JobCancelled``；撞上版本冲突返回 False（调用方重读重试）。"""
        found = await _JOBS.get(self._storage.documents, scope, job_id)
        if found is None:
            raise NotFoundError(f"没有派工 {job_id}")
        job, doc = found
        if job.state in TERMINAL:
            raise ConflictError(f"派工已是「{job.state}」，不能取消")
        new = transition(job, "cancelled", at=self._clock())
        try:
            await _JOBS.write(self._storage, scope, new, label=doc.label,
                              expected_version=doc.version,
                              event=("workshop.JobCancelled", JobCancelled(job_id=job_id)))
        except VersionConflict:
            return False  # 调度器刚改过它：重读再判
        return True

    async def jobs(self, scope: Scope, *, commission_id: str | None = None,
                   state: JobState | None = None) -> list[Job]:
        """按委托或状态列这位主人的派工，先派的在前。"""
        where: dict[str, Any] = {}
        if commission_id is not None:
            where["commission_id"] = commission_id
        if state is not None:
            where["state"] = state
        return [job for job, _ in await _JOBS.find(self._storage.documents, scope,
                                                   where=where or None)]
