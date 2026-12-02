"""一件派工的一次执行：取输入、调执行器、验收、重做一次、存成果、改状态、发事件。

并发规矩（Review Focus 1）：每次写派工都带读到的 ``expected_version``；撞上版本冲突就重读，
派工已到终态（多半是主人取消了）就就此停下，什么都不再写——不存成果、不改状态。
被取消（``CancelledError``）时一个字都不写：主人的取消已经先写了 ``cancelled``，进程死掉
则由重启时的 ``recover_all`` 把干到一半的活重排。
"""

from __future__ import annotations

import asyncio
import logging
from dataclasses import dataclass
from typing import TYPE_CHECKING

from server.contexts.workshop.adapters.jobs import JobDocuments
from server.contexts.workshop.application.acceptance import check, parse_manifest
from server.contexts.workshop.application.ports import JobInput, RunRequest
from server.contexts.workshop.domain.job import TERMINAL, redo_after_rejection, transition
from server.contexts.workshop.domain.kinds import KIND_CONTENT_TYPES
from server.contexts.workshop.domain.labels import strictest
from server.contexts.workshop.events import (
    JobAccepted,
    JobBlocked,
    JobFailed,
    JobStarted,
)
from server.kernel.errors import (
    ConflictError,
    InvalidRequestError,
    NotFoundError,
    RuntimeUnavailableError,
)
from server.kernel.models.ports import ModelError
from server.kernel.scope import Actor
from server.kernel.storage.ports import VersionConflict

if TYPE_CHECKING:
    from collections.abc import Callable
    from datetime import datetime

    from pydantic import BaseModel

    from server.contexts.vault.api import VaultApi, VaultArtifacts
    from server.contexts.workshop.application.acceptance import Delivered
    from server.contexts.workshop.application.ports import JobExecutor, RunResult
    from server.contexts.workshop.domain.job import Job
    from server.kernel.scope import Label, Scope
    from server.kernel.storage.ports import Document, Storage

logger = logging.getLogger(__name__)

RUNNER_ACTOR = "workshop.runner"
"""调度器签系统作用域时用的执行者 id。"""

_JOBS = JobDocuments()
_CHECKS = ["manifest", "format", "content"]
_ALTERNATIVES: dict[str, tuple[str, ...]] = {
    "secret_input": ("把机密材料换成去掉机密内容的版本后再派",
                     "这件活由主人亲自处理，不交给匠人"),
    "input_missing": ("把缺的文件重新放进资料库后再派", "改用资料库里现有的文件重新派"),
    "timeout": ("把活拆小一些再分几次派", "放宽单件派工的时间上限后重新派"),
    "acceptance_failed": ("按验收意见把要求说清楚后重新派",
                          "由主人在资料库里自己上传成品"),
    "model_unavailable": ("检查模型密钥与服务商状态，恢复后重新派",
                          "模型恢复前由主人在资料库里自己上传成品"),
    "sandbox_unavailable": ("等执行环境恢复后重新派", "由主人在资料库里自己上传成品"),
    "executor_error": ("稍后重新派一次", "由主人在资料库里自己上传成品"),
    "internal_error": ("稍后重新派一次", "由主人在资料库里自己上传成品"),
}


@dataclass(frozen=True)
class Deps:
    """执行一件派工要用的东西与上限。"""

    storage: Storage
    vault: VaultApi
    artifacts: VaultArtifacts
    executor: JobExecutor
    clock: Callable[[], datetime]
    max_seconds: float
    max_bytes: int


class Gone(Exception):  # noqa: N818 —— 内部信号，不是错误
    """派工在别处已到终态（多半被取消）：本次执行就此停下，什么都不再写。"""


async def save(deps: Deps, scope: Scope, old: Document, new: Job,
               event: tuple[str, BaseModel] | None = None) -> Document:
    """按读到的版本写派工与事件；冲突时重读，已到终态抛 ``Gone``，否则抛 ``ConflictError``。"""
    try:
        return await _JOBS.write(deps.storage, scope, new, label=old.label,
                                 expected_version=old.version, event=event)
    except VersionConflict:
        raise await _moved(deps, scope, new.id) from None


async def _moved(deps: Deps, scope: Scope, job_id: str) -> Exception:
    """派工被别人改过：终态（或已不在）给 ``Gone``，否则给 ``ConflictError``。"""
    found = await _JOBS.get(deps.storage.documents, scope, job_id)
    if found is None or found[0].state in TERMINAL:
        return Gone(job_id)
    return ConflictError(f"派工 {job_id} 被并发修改（现在是「{found[0].state}」）")


def _failed_event(job: Job, reason: str, alternatives: tuple[str, ...]) -> tuple[
        str, BaseModel]:
    """``JobFailed``；替代办法至少一条。"""
    if not alternatives:
        raise ValueError("JobFailed 的替代办法至少一条")
    return ("workshop.JobFailed", JobFailed(
        job_id=job.id, reason_code=reason, alternatives=list(alternatives)))


def _failed(job: Job, reason: str, alternatives: tuple[str, ...], at: datetime) -> tuple[
        Job, tuple[str, BaseModel]]:
    """失败后的派工与它的 ``JobFailed``。"""
    new = transition(job, "failed", at=at, reason_code=reason)
    return new, _failed_event(job, reason, alternatives)


async def fail_for_upstream(deps: Deps, system: Scope, job: Job, doc: Document,
                            upstream: str, artisan_id: str | None, state: str) -> None:
    """上游没成（失败、取消或已不在）：下游直接 failed，第一条替代办法指名那位上游。"""
    who = f"上游匠人「{artisan_id or '未知'}」的派工 {upstream}"
    alternatives = (f"{who}没有完成（{state}）：重新派它，成功后再接力给这位匠人",
                    "不等上游，把需要的材料直接交给这位匠人重新派")
    new, event = _failed(job, "upstream_failed", alternatives, deps.clock())
    try:
        await save(deps, system, doc, new, event)
    except Gone:
        logger.info("派工 %s 已到终态，不再按上游失败处理", job.id)


def _started(job: Job) -> tuple[str, BaseModel]:
    """这次尝试的 ``JobStarted``（带第几次）。"""
    return ("workshop.JobStarted", JobStarted(
        job_id=job.id, artisan_id=job.artisan_id, relay_from=list(job.relay_from),
        attempt=job.attempt))


class Execution:
    """一件派工的一次完整执行（含验收不过后的一次重做）。"""

    def __init__(self, deps: Deps, system: Scope, job: Job, doc: Document) -> None:
        """``system`` 是调度器的系统作用域；匠人干的事用换成匠人的作用域写。"""
        self._d = deps
        self._system = system
        self._artisan = system.as_actor(Actor("artisan", job.artisan_id))
        self._job = job
        self._doc = doc

    async def run(self) -> None:
        """跑完这件派工；派工在别处到了终态就停下（记日志）。

        意外错误（存储出错、并发改成了别的非终态等）记日志后尽量把派工写成 failed
        （``internal_error``），免得它停在 queued 被一遍遍重新调度；这一步也失败就往外抛。
        """
        try:
            await self._run()
        except Gone:
            logger.info("派工 %s 已在别处到终态，本次执行停下，不再写", self._job.id)
        except Exception:
            logger.exception("派工 %s 执行中出了意外错误", self._job.id)
            await self._fail_hard()

    async def _fail_hard(self) -> None:
        """意外错误后的收场：重读最新版本再写 failed；已到终态就不写。"""
        found = await _JOBS.get(self._d.storage.documents, self._system, self._job.id)
        if found is None or found[0].state in TERMINAL:
            return
        self._job, self._doc = found
        try:
            await self._fail(self._system, "internal_error")
        except Gone:
            logger.info("派工 %s 已在别处到终态", self._job.id)

    async def _save(self, scope: Scope, new: Job, event: tuple[str, BaseModel] | None = None,
                    ) -> None:
        """写派工并记下新版本。"""
        self._doc = await save(self._d, scope, self._doc, new, event)
        self._job = new

    async def _fail(self, scope: Scope, reason: str) -> None:
        """失败收场。"""
        new, event = _failed(self._job, reason, _ALTERNATIVES[reason], self._d.clock())
        await self._save(scope, new, event)

    async def _run(self) -> None:
        """主流程：输入 → 机密检查 → running → 干活与验收（至多重做一次）。"""
        try:
            inputs, labels = await self._gather()
        except NotFoundError:
            logger.warning("派工 %s 的输入已不在资料库里", self._job.id)
            await self._fail(self._system, "input_missing")
            return
        if any(label.sensitivity == "secret" for label in labels):
            await self._fail(self._system, "secret_input")
            return
        # 成果标签：输入里最严的，再并上派工自己的标签（派工时按输入算的，带着派工的隔间）
        out_label = strictest((*labels, self._doc.label), compartment=self._doc.label.compartment)
        running = transition(self._job, "running", at=self._d.clock())
        await self._save(self._artisan, running, _started(running))
        while True:
            result = await self._attempt(inputs, labels)
            if result is None:
                return
            if result.needs:
                await self._block(result.needs)
                return
            await self._save(self._artisan,
                             transition(self._job, "accepting", at=self._d.clock()))
            problems, delivered = self._judge(result)
            if not problems:
                await self._accept(delivered, out_label)
                return
            if not await self._reject(problems):
                return

    async def _gather(self) -> tuple[tuple[JobInput, ...], tuple[Label, ...]]:
        """取主人的输入文件与上游成果（只读副本）及它们的标签；不在了抛 ``NotFoundError``。"""
        d, scope = self._d, self._system
        inputs: list[JobInput] = []
        labels: list[Label] = []
        for file_id in self._job.inputs:
            info = await d.artifacts.info(scope, file_id)
            if info.deleted_at is not None:
                raise NotFoundError(f"文件 {file_id} 已删除")
            content = await d.vault.get(scope, file_id)
            inputs.append(JobInput(content.ref.name, content.ref.content_type, content.data, None))
            labels.append(info.label)
        for upstream in self._job.relay_from:
            found = await _JOBS.get(d.storage.documents, scope, upstream)
            if found is None:
                raise NotFoundError(f"上游派工 {upstream} 不在了")
            for artifact_id in found[0].artifacts:
                art = await d.artifacts.artifact(scope, artifact_id)
                content = await d.vault.get(scope, art.file_id, version=art.version)
                info = await d.artifacts.info(scope, art.file_id)
                inputs.append(JobInput(art.name, art.content_type, content.data, upstream))
                labels.append(info.label)
        return tuple(inputs), tuple(labels)

    async def _attempt(self, inputs: tuple[JobInput, ...],
                       labels: tuple[Label, ...]) -> RunResult | None:
        """调一次执行器（限时）；出错就写 failed 并返回 ``None``。取消照常往外抛。"""
        job = self._job
        request = RunRequest(job.id, job.attempt, job.artisan_id, job.brief, inputs,
                             job.expected, job.required_sections, job.feedback,
                             job.commission_id, labels, self._artisan)
        try:
            async with asyncio.timeout(self._d.max_seconds):
                return await self._d.executor.run(request)
        except TimeoutError:
            logger.warning("派工 %s 超过 %s 秒，已取消", job.id, self._d.max_seconds)
            await self._fail(self._artisan, "timeout")
        except ModelError as exc:
            logger.warning("派工 %s 调模型失败：%s", job.id, exc.code)
            await self._fail(self._system, "model_unavailable")
        except RuntimeUnavailableError as exc:
            logger.warning("派工 %s 的执行环境不可用：%s", job.id, exc.code)
            await self._fail(self._system, "sandbox_unavailable")
        except Exception:
            logger.exception("派工 %s 的执行器出错", job.id)
            await self._fail(self._artisan, "executor_error")
        return None

    async def _block(self, needs: str) -> None:
        """卡住：blocked，由匠人发 ``JobBlocked``。"""
        new = transition(self._job, "blocked", at=self._d.clock(), blocker=needs,
                         reason_code="needs_input")
        await self._save(self._artisan, new, ("workshop.JobBlocked", JobBlocked(
            job_id=self._job.id, reason_code="needs_input", needs=needs)))

    def _judge(self, result: RunResult) -> tuple[tuple[str, ...], tuple[Delivered, ...]]:
        """验收：返回问题（空表示通过）与通过的文件。"""
        if result.manifest is None:
            return ("没有交付清单",), ()
        try:
            manifest = parse_manifest(result.manifest)
        except InvalidRequestError as exc:
            return (f"交付清单不合格：{exc.message}",), ()
        names = [e.name for e in manifest.artifacts]
        duplicated = sorted({n for n in names if names.count(n) > 1})
        report, delivered = check(manifest, result.files, expected=self._job.expected,
                                  required_sections=self._job.required_sections,
                                  max_bytes=self._d.max_bytes)
        problems = report.problems + tuple(f"成果文件名重复：{n}" for n in duplicated)
        return problems, delivered

    async def _reject(self, problems: tuple[str, ...]) -> bool:
        """验收不过：第一次带意见重做（返回 True），第二次 failed（返回 False）。"""
        new = redo_after_rejection(self._job, feedback="；".join(problems), at=self._d.clock())
        if new.state == "failed":
            await self._save(self._artisan, new, _failed_event(
                new, "acceptance_failed", _ALTERNATIVES["acceptance_failed"]))
            return False
        await self._save(self._artisan, new, _started(new))
        return True

    async def _accept(self, delivered: tuple[Delivered, ...], label: Label) -> None:
        """验收通过：确认还没被取消，逐个存成果（匠人作用域），再按版本改 accepted。"""
        current = await _JOBS.get(self._d.storage.documents, self._system, self._job.id)
        if current is None or current[1].version != self._doc.version:
            raise await _moved(self._d, self._system, self._job.id)
        ids: list[str] = []
        job = self._job
        for item in delivered:
            info = await self._d.artifacts.store_artifact(
                self._artisan, item.name, item.data, KIND_CONTENT_TYPES[item.kind], label=label,
                job_id=job.id, artisan_id=job.artisan_id, commission_id=job.commission_id,
                matter_id=job.matter_id)
            ids.append(info.id)
        done = transition(job, "accepted", at=self._d.clock(), artifacts=tuple(ids),
                          blocker=None)
        await self._save(self._artisan, done, ("workshop.JobAccepted", JobAccepted(
            job_id=job.id, artifact_ids=ids, checks_passed=_CHECKS)))
