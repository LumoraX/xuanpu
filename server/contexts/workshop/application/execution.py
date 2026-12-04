"""一件派工的一次执行：取输入、调执行器、验收、重做一次、存成果、改状态、发事件。

并发规矩（Review Focus 1）：每次写派工都带读到的 ``expected_version``；撞上版本冲突就重读，
派工已到终态（多半是主人取消了）就就此停下，什么都不再写——不存成果、不改状态。
被取消（``CancelledError``）时一个字都不写：主人的取消已经先写了 ``cancelled``，进程死掉
则由重启时的 ``recover_all`` 把干到一半的活重排。
"""

from __future__ import annotations

import asyncio
import contextlib
import logging
from dataclasses import dataclass
from typing import TYPE_CHECKING, Any

from server.contexts.workshop.adapters.jobs import JobDocuments
from server.contexts.workshop.application.acceptance import check, parse_manifest
from server.contexts.workshop.application.compare_check import (
    compare_delivery_problems,
    participant_conclusions,
)
from server.contexts.workshop.application.inputs import read, sources
from server.contexts.workshop.application.ports import RunRequest
from server.contexts.workshop.application.research import (
    findings_without_tools,
    research_problems,
    research_sections,
)
from server.contexts.workshop.domain.job import TERMINAL, redo_after_rejection, transition
from server.contexts.workshop.domain.kinds import KIND_CONTENT_TYPES
from server.contexts.workshop.domain.labels import artifact_label, model_input_labels, strictest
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
from server.kernel.scope import Actor, Label
from server.kernel.storage.ports import VersionConflict

if TYPE_CHECKING:
    from collections.abc import Callable, Coroutine
    from contextlib import AbstractAsyncContextManager
    from datetime import datetime

    from pydantic import BaseModel

    from server.contexts.vault.api import VaultApi, VaultArtifacts
    from server.contexts.workshop.api import ArtisanInfo
    from server.contexts.workshop.application.acceptance import Delivered
    from server.contexts.workshop.application.ports import (
        ArtisanRoster,
        JobExecutor,
        JobInput,
        RunResult,
    )
    from server.contexts.workshop.domain.job import Job
    from server.kernel.scope import Scope
    from server.kernel.storage.ports import Document, Storage

logger = logging.getLogger(__name__)

RUNNER_ACTOR = "workshop.runner"
"""调度器签系统作用域时用的执行者 id。"""

_JOBS = JobDocuments()
COMMIT_SECONDS = 60.0
"""提交段（存成果、改 accepted）的时限；超时按提交失败处理。"""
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
    """一次尝试（一次 ``executor.run``）的时限，不是整件派工的。"""
    max_bytes: int
    roster: ArtisanRoster | None = None
    """匠人名册（第 3 波：验收要看名片的 ``produces`` 与会诊参与者的名字）；没给时 ``json`` 一律不收。"""

    def card(self, artisan_id: str) -> ArtisanInfo | None:
        """一位匠人的名片；名册没给或没有这位交回 ``None``。"""
        if self.roster is None:
            return None
        return next((a for a in self.roster.artisans() if a.id == artisan_id), None)


class Gone(Exception):  # noqa: N818 —— 内部信号，不是错误
    """派工在别处已到终态（多半被取消）：本次执行就此停下，什么都不再写。"""


async def shielded(work: Coroutine[Any, Any, None]) -> None:
    """把一段关键的写做完，不让任务取消打断它；做完后再把收到的取消往外抛。

    关键段自己要有时限（见 ``COMMIT_SECONDS``），否则挂住的存储会让停机一直等下去。
    """
    task = asyncio.ensure_future(work)
    try:
        await asyncio.shield(task)
    except asyncio.CancelledError:
        while not task.done():  # 关键段还在写：等它写完（期间再来的取消一并延后）
            with contextlib.suppress(asyncio.CancelledError):
                await asyncio.wait({task})
        exc = None if task.cancelled() else task.exception()
        if isinstance(exc, Gone):
            logger.info("被取消时关键段发现派工已到终态（正常的竞争）")
        elif exc is not None:
            logger.error("被取消时关键段也出了错", exc_info=exc)
        raise


async def save(deps: Deps, scope: Scope, old: Document, new: Job,
               event: tuple[str, BaseModel] | None = None, *, label: Label | None = None,
               ) -> Document:
    """按读到的版本写派工与事件；冲突时重读，已到终态抛 ``Gone``，否则抛 ``ConflictError``。

    ``label`` 给了就换成它（只会更严：卡点说明出自外部内容时标外部）；不给沿用读到的。
    """
    try:
        return await _JOBS.write(deps.storage, scope, new, label=label or old.label,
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


def _with_external(label: Label, touched: bool) -> Label:
    """用过联网工具、交回过外部内容的：成果标签并上外部（契约稿第 9.2 节「成果的标签取最严的」）。

    ``touched`` 按整件派工算（任一次尝试读过外部内容都算：验收意见会把上一次的外部片段带进重做的交代）。
    给模型的输入标签不变（仍是派工的标签），否则 R2 会拒掉匠人后续的每次模型调用。
    """
    if not touched:
        return label
    return strictest((label, Label(label.compartment, "external")), compartment=label.compartment)


class Execution:
    """一件派工的一次完整执行（含验收不过后的一次重做）。"""

    def __init__(self, deps: Deps, system: Scope, job: Job, doc: Document,
                 guard: Callable[[], AbstractAsyncContextManager[None]]) -> None:
        """``system`` 是调度器的系统作用域；匠人干的事用换成匠人的作用域写。

        ``guard`` 给出这件派工的提交锁（与取消共用，见 ``JobRunner.guard``）。
        """
        self._d = deps
        self._guard = guard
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
                    *, label: Label | None = None) -> None:
        """写派工并记下新版本。"""
        self._doc = await save(self._d, scope, self._doc, new, event, label=label)
        self._job = new

    async def _fail(self, scope: Scope, reason: str) -> None:
        """失败收场。"""
        new, event = _failed(self._job, reason, _ALTERNATIVES[reason], self._d.clock())
        await self._save(scope, new, event)

    async def _run(self) -> None:
        """主流程：输入 → 机密检查 → running → 干活与验收（至多重做一次）。"""
        d = self._d
        try:
            # 先只看标签：有机密的就一个字节都不读
            found = await sources(d.storage.documents, d.artifacts, self._system, self._job)
            labels = tuple(src.label for src in found)
            # 派工文档的标签含交代本身的标签：交代机密的同样不交给模型
            if any(label.sensitivity == "secret" for label in (*labels, self._doc.label)):
                await self._fail(self._system, "secret_input")
                return
            inputs = await read(d.vault, self._system, found)
        except NotFoundError:
            logger.warning("派工 %s 的输入已不在资料库里", self._job.id)
            await self._fail(self._system, "input_missing")
            return
        # 成果标签：输入里最严的，再并上派工自己的标签（派工时按交代与输入算的，带着派工的隔间）；
        # 成果是模型写的，trust 至多 inferred（主人的输入也不让成果升成 owner）
        out_label = artifact_label((*labels, self._doc.label),
                                   compartment=self._doc.label.compartment)
        running = transition(self._job, "running", at=self._d.clock())
        await self._save(self._artisan, running, _started(running))
        touched = False
        while True:
            result = await self._attempt(inputs, model_input_labels(labels, self._doc.label))
            if result is None:
                return
            touched = touched or result.touched_external
            if result.needs:
                await self._block(result.needs, _with_external(self._doc.label, touched))
                return
            await self._save(self._artisan,
                             transition(self._job, "accepting", at=self._d.clock()))
            problems, delivered = await self._judge(result, inputs)
            if not problems:
                await self._accept(delivered, _with_external(out_label, touched))
                return
            if not await self._reject(problems):
                return

    async def _attempt(self, inputs: tuple[JobInput, ...],
                       labels: tuple[Label, ...]) -> RunResult | None:
        """调一次执行器（限时）；出错就写 failed 并返回 ``None``。取消照常往外抛。

        时限 ``max_seconds``（配置 ``max_job_seconds``）按每一次尝试算：验收不过重做的那一次
        另起一个时限，所以一件派工最长约两倍。
        """
        job = self._job
        request = RunRequest(job.id, job.attempt, job.artisan_id, job.brief, inputs,
                             job.expected, job.required_sections, job.feedback,
                             job.commission_id, labels, self._artisan, tools=job.tools)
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

    async def _block(self, needs: str, label: Label) -> None:
        """卡住：blocked，由匠人发 ``JobBlocked``；读过外部内容的卡点说明标外部（``label``）。"""
        new = transition(self._job, "blocked", at=self._d.clock(), blocker=needs,
                         reason_code="needs_input")
        await self._save(self._artisan, new, ("workshop.JobBlocked", JobBlocked(
            job_id=self._job.id, reason_code="needs_input", needs=needs)), label=label)

    async def _judge(self, result: RunResult, inputs: tuple[JobInput, ...]) -> tuple[
            tuple[str, ...], tuple[Delivered, ...]]:
        """验收：返回问题（空表示通过）与通过的文件。

        第 3 波：调研派工（带 ``tools``）另查 ``findings.json`` 与出处；会诊的比对派工另按比对规则查。
        """
        if result.manifest is None:
            return ("没有交付清单",), ()
        try:
            manifest = parse_manifest(result.manifest)
        except InvalidRequestError as exc:
            return (f"交付清单不合格：{exc.message}",), ()
        names = [e.name for e in manifest.artifacts]
        duplicated = sorted({n for n in names if names.count(n) > 1})
        job = self._job
        researching = bool(job.tools)
        sections = research_sections(job.required_sections) if researching else (
            job.required_sections)
        report, delivered = check(manifest, result.files, expected=job.expected,
                                  required_sections=sections, max_bytes=self._d.max_bytes)
        problems = report.problems + tuple(f"成果文件名重复：{n}" for n in duplicated)
        card = self._d.card(job.artisan_id)
        if any(e.kind == "json" for e in manifest.artifacts) and (
                card is None or "json" not in card.produces):
            problems += ("这位匠人不交 json 成果",)
        if researching:
            problems += research_problems(delivered, result.sources)
        else:  # 没带联网工具也交了 findings.json：照样按（空的）账本核，编不出发现
            problems += findings_without_tools(delivered)
        if job.consult_role == "compare":
            conclusions = await participant_conclusions(
                self._d.storage.documents, self._system, inputs, self._d.card)
            problems += compare_delivery_problems(delivered, conclusions)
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
        """验收通过：在这件派工的提交锁里、不受取消打断地存成果并改 accepted。

        同进程的取消也拿这把锁（``WorkshopService.cancel``），所以要么取消在先——这里重读发现
        已终态，一份成果都不存；要么取消在后——看到 accepted，取消抛 ``ConflictError``。
        """
        await shielded(self._commit(delivered, label))

    async def _commit(self, delivered: tuple[Delivered, ...], label: Label) -> None:
        """提交段（限时 ``COMMIT_SECONDS``）：重读确认 → 逐个存成果（匠人作用域）→ 按版本改 accepted。

        出错时（含超时、别的进程的取消抢先写了终态）先重读：其实已经 accepted（写落了库、
        只是回执丢了）就当成功；确定没落就丢掉这件派工已存的成果，再把原来的异常抛出去——
        不是 accepted 的派工在资料库里不留成果。重读也失败就是「不知道」：不丢（可能已经
        accepted），原异常照抛，孤儿留给重启清扫（它只碰 cancelled / failed 的派工）。
        """
        async with self._guard():
            try:
                async with asyncio.timeout(COMMIT_SECONDS):
                    await self._commit_steps(delivered, label)
            except BaseException:
                landed = await self._landed()
                if landed is True:
                    return
                if landed is False:
                    await self._discard()
                raise

    async def _commit_steps(self, delivered: tuple[Delivered, ...], label: Label) -> None:
        """提交段本身。"""
        current = await _JOBS.get(self._d.storage.documents, self._system, self._job.id)
        if current is None or current[1].version != self._doc.version:
            raise await _moved(self._d, self._system, self._job.id)
        job = self._job
        ids = [await self._store(item, label) for item in delivered]
        done = transition(job, "accepted", at=self._d.clock(), artifacts=tuple(ids),
                          blocker=None)
        await self._save(self._artisan, done, ("workshop.JobAccepted", JobAccepted(
            job_id=job.id, artifact_ids=ids, checks_passed=_CHECKS)))

    async def _landed(self) -> bool | None:
        """提交段报错后重读：accepted 交 True，确定不是交 False；读也失败交 None（不知道，记日志）。"""
        try:
            found = await _JOBS.get(self._d.storage.documents, self._system, self._job.id)
        except Exception:
            logger.exception("提交段出错后重读派工 %s 也失败，不知道落没落，不丢成果", self._job.id)
            return None
        if found is None or found[0].state != "accepted":
            return False
        logger.warning("派工 %s 改 accepted 时报错，但重读看到已落库，按成功处理", self._job.id)
        self._job, self._doc = found
        return True

    async def _discard(self) -> None:
        """丢掉这件派工已存的成果；丢也失败只记日志（恢复时再丢），不盖住原来的异常。"""
        try:
            dropped = await self._d.artifacts.discard_job_artifacts(self._system, self._job.id)
        except Exception:
            logger.exception("丢弃派工 %s 的成果失败，留给重启恢复时再丢", self._job.id)
            return
        if dropped:
            logger.warning("派工 %s 没能改成 accepted，丢掉已存的 %s 个成果文件",
                           self._job.id, dropped)

    async def _store(self, item: Delivered, label: Label) -> str:
        """存一份成果，返回成果 id。"""
        job = self._job
        info = await self._d.artifacts.store_artifact(
            self._artisan, item.name, item.data, KIND_CONTENT_TYPES[item.kind], label=label,
            job_id=job.id, artisan_id=job.artisan_id, commission_id=job.commission_id,
            matter_id=job.matter_id)
        return info.id
