"""会诊的发起、查询与推进（N7 设计稿第 5.6 节）。

- 发起（``start_consult``）：一个事务里写会诊文档与每位参与者的派工，发 ``ConsultStarted``；
- 推进（``ConsultCoordinator``）：订阅工坊自己的派工事件，按派工的终态推进会诊——**状态驱动**：每次都重读会诊
  与它的派工，按版本号比较交换写，同一事件投两次、两个进程同时推进都只派一次比对；启动时对进行中的
  会诊对一次账；
- 参与者卡住：记下要什么，以系统作用域取消，按「没交结论」算；交回结论的 ≥2 位才派比对，不足就写一件
  直接失败的比对派工（``consult_insufficient``，信封带委托号，L8 照第一版回报卡点）。
"""

from __future__ import annotations

import logging
from datetime import datetime  # noqa: TC003 —— 运行时构造
from typing import TYPE_CHECKING, Any

from ulid import ULID

from server.contexts.workshop.adapters.consults import ConsultDocuments
from server.contexts.workshop.adapters.jobs import JobDocuments
from server.contexts.workshop.api import ConsultId, JobId, JobSpec
from server.contexts.workshop.application.sections import blocks
from server.contexts.workshop.domain.consult import (
    COMPARE_SECTIONS,
    LIVE,
    PARTICIPANT_SECTIONS,
    TEXT_KINDS,
    Consult,
    compare_brief,
    compose_conclusion,
    parse_compare,
    participant_brief,
)
from server.contexts.workshop.domain.errors import WorkshopRequestError
from server.contexts.workshop.domain.job import TERMINAL, Job
from server.contexts.workshop.domain.labels import strictest
from server.contexts.workshop.events import ConsultConcluded, ConsultStarted, JobFailed
from server.kernel.errors import ConflictError, NotFoundError
from server.kernel.scope import Label, OwnerInactive
from server.kernel.storage.ports import VersionConflict

if TYPE_CHECKING:
    from collections.abc import Callable

    from server.contexts.vault.api import VaultApi, VaultArtifacts
    from server.contexts.workshop.api import ArtisanInfo, ConsultSpec, ConsultStatus
    from server.contexts.workshop.application.service import WorkshopService
    from server.kernel.events.envelope import EventEnvelope
    from server.kernel.scope import OwnerId, Scope, ScopeIssuer
    from server.kernel.storage.ports import Document

logger = logging.getLogger(__name__)

COORDINATOR_ACTOR = "workshop.consult"
"""协调者签系统作用域时用的执行者 id。"""

COMPARE_ARTISAN = "researcher"
"""比对派给调研匠人（它带 ``consult-compare`` 技能）。"""

JOB_EVENTS = ("workshop.JobAccepted", "workshop.JobFailed", "workshop.JobCancelled",
              "workshop.JobBlocked")
"""协调者订阅的派工事件。"""

_CONSULTS = ConsultDocuments()
_JOBS = JobDocuments()
_RETRIES = 5


def _cards(service: WorkshopService, spec: ConsultSpec) -> list[ArtisanInfo]:
    """校验参与者：2 到上限位、不重复、都认识、都交得出文字结论（不合规抛 ``WorkshopRequestError``）。"""
    ids = spec.artisan_ids
    if not 2 <= len(ids) <= service.consult_max or len(set(ids)) != len(ids):
        raise WorkshopRequestError(f"会诊要 2 到 {service.consult_max} 位不重复的匠人")
    cards: list[ArtisanInfo] = []
    for artisan_id in ids:
        try:
            card = service.card(artisan_id)
        except NotFoundError as exc:
            raise WorkshopRequestError(f"没有匠人 {artisan_id}") from exc
        if not any(k in card.produces for k in TEXT_KINDS):
            raise WorkshopRequestError(f"匠人 {artisan_id} 交不了文字结论，不能会诊")
        cards.append(card)
    offered = {t for card in cards for t in card.tools}
    extra = [t for t in spec.tools if t not in offered]
    if extra:
        raise WorkshopRequestError(f"参与者的名片上都没有：{'、'.join(extra)}")
    return cards


async def start_consult(service: WorkshopService, scope: Scope, spec: ConsultSpec,
                        clock: Callable[[], datetime]) -> ConsultId:
    """开一场会诊：校验、一个事务里写会诊与参与派工、发 ``ConsultStarted``、排调度。"""
    if not service.research:
        raise WorkshopRequestError("会诊没有打开（v2.research）")
    cards = _cards(service, spec)
    lock_version = await _live_check(service, scope, spec.commission_id)
    consult_id = ConsultId(f"cns_{ULID()}")
    writes = []
    for card in cards:
        expected = next(k for k in TEXT_KINDS if k in card.produces)
        tools = tuple(t for t in spec.tools if t in card.tools)
        job, label = await service.new_job(scope, JobSpec(
            card.id, participant_brief(spec.question), inputs=spec.inputs,
            commission_id=spec.commission_id, matter_id=spec.matter_id, expected=(expected,),
            required_sections=PARTICIPANT_SECTIONS, labels=spec.labels, tools=tools),
            consult_id=consult_id, consult_role="participant")
        writes.append((job, label, None, None))
    label = strictest([w[1] for w in writes], compartment=scope.compartment)
    consult = Consult(
        id=consult_id, question=spec.question, artisan_ids=spec.artisan_ids,
        participant_job_ids=tuple(w[0].id for w in writes), compare_job_id=None,
        state="running", conclusion=None, agreements=(), disagreements=(), needs_by_job={},
        commission_id=spec.commission_id, matter_id=spec.matter_id, tools=spec.tools,
        created_at=clock())
    started = ("workshop.ConsultStarted", ConsultStarted(
        consult_id=consult_id, artisan_ids=list(spec.artisan_ids),
        job_ids=list(consult.participant_job_ids)))
    try:
        await _CONSULTS.write(service.storage, scope, consult, label=label, expected_version=None,
                              jobs=writes, lock=True, lock_version=lock_version, event=started)
    except VersionConflict as exc:
        raise ConflictError("这件委托已经有一场进行中的会诊") from exc
    service.kick(scope)
    return consult_id


async def _live_check(service: WorkshopService, scope: Scope,
                      commission_id: str | None) -> int | None:
    """同一委托已有进行中的会诊抛 ``ConflictError``；交回占位文档的版本（没有为 ``None``）。"""
    if commission_id is None:
        return None
    held = await _CONSULTS.lock(service.storage.documents, scope, commission_id)
    if held is None:
        return None
    found = await _CONSULTS.get(service.storage.documents, scope, held[0])
    if found is not None and found[0].state in LIVE:
        raise ConflictError("这件委托已经有一场进行中的会诊")
    return held[1]


async def consult_status(service: WorkshopService, scope: Scope,
                         consult_id: ConsultId) -> ConsultStatus:
    """查一场会诊；没有（或属于别的主人）抛 ``NotFoundError``。成果：比对的在前，参与者的在后。"""
    found = await _CONSULTS.get(service.storage.documents, scope, consult_id)
    if found is None:
        raise NotFoundError(f"没有会诊 {consult_id}")
    consult = found[0]
    artifacts: list[str] = []
    jobs = ((consult.compare_job_id,) if consult.compare_job_id else ()) + \
        consult.participant_job_ids
    for job_id in jobs:
        job = await _JOBS.get(service.storage.documents, scope, job_id)
        if job is not None:
            artifacts.extend(job[0].artifacts)
    return consult.status(tuple(artifacts))


async def consult_view(service: WorkshopService, scope: Scope, consult_id: str) -> dict[str, Any]:
    """HTTP 视图：状态取 ``consult_status``，问题与参与匠人取会诊文档。"""
    status = await consult_status(service, scope, ConsultId(consult_id))
    found = await _CONSULTS.get(service.storage.documents, scope, consult_id)
    assert found is not None  # consult_status 已确认存在
    consult = found[0]
    return {"consult_id": status.consult_id, "question": consult.question,
            "state": status.state, "artisan_ids": list(consult.artisan_ids),
            "conclusion": status.conclusion, "agreements": list(status.agreements),
            "disagreements": list(status.disagreements),
            "artifact_ids": list(status.artifact_ids)}


class ConsultCoordinator:
    """按派工的终态推进会诊（状态驱动、比较交换、可重放）。"""

    def __init__(self, service: WorkshopService, issuer: ScopeIssuer, vault: VaultApi,
                 artifacts: VaultArtifacts, clock: Callable[[], datetime]) -> None:
        """注入工坊服务、签发器、资料库与时钟。"""
        self._service = service
        self._issuer = issuer
        self._vault = vault
        self._artifacts = artifacts
        self._clock = clock

    async def _system(self, owner_id: OwnerId) -> Scope:
        """这位主人的系统作用域。"""
        return await self._issuer.system(owner_id, actor_id=COORDINATOR_ACTOR)

    async def on_job_event(self, envelope: EventEnvelope) -> None:
        """派工到了终态或卡住：它属于哪场会诊就推进哪场；不属于会诊的不管。"""
        scope = await self._system(envelope.owner_id)
        found = await _JOBS.get(self._service.storage.documents, scope,
                                str(envelope.payload["job_id"]))
        if found is None or found[0].consult_id is None:
            return
        await self.advance(scope, ConsultId(found[0].consult_id))

    async def reconcile_all(self) -> None:
        """启动时：每位主人进行中的会诊各对一次账；不是 active 的主人跳过（记日志）。"""
        async for owner_id in self._service.storage.owners():
            try:
                await self.reconcile(owner_id)
            except OwnerInactive:
                logger.warning("主人 %s 不是 active，跳过会诊对账", owner_id)

    async def reconcile(self, owner_id: OwnerId) -> None:
        """启动时对账：这位主人进行中的会诊各推进一次。"""
        scope = await self._system(owner_id)
        for consult, _ in await _CONSULTS.find(self._service.storage.documents, scope,
                                               where={"state": {"$in": sorted(LIVE)}}):
            try:
                await self.advance(scope, consult.id)
            except Exception:  # 一场出错不拦下别的会诊：记下，留给下一次事件或对账
                logger.exception("会诊 %s 对账时出错", consult.id)

    async def advance(self, scope: Scope, consult_id: ConsultId) -> None:
        """推进一场会诊到当前派工状态所允许的最远处；撞上版本冲突就重读再来。"""
        for _ in range(_RETRIES):
            try:
                await self._step(scope, consult_id)
                return
            except VersionConflict:
                continue  # 别处刚推进过：重读再判
        logger.warning("会诊 %s 推进时屡次撞上并发修改，留给下一次事件或对账", consult_id)

    async def _step(self, scope: Scope, consult_id: ConsultId) -> None:
        """读一次、判一次、写一次。"""
        found = await _CONSULTS.get(self._service.storage.documents, scope, consult_id)
        if found is None:
            return
        consult, doc = found
        if consult.state == "running":
            await self._participants(scope, consult, doc)
        elif consult.state == "comparing":
            await self._compare_done(scope, consult, doc)

    async def _jobs(self, scope: Scope, ids: tuple[JobId, ...]) -> list[tuple[Job, Document]]:
        """读派工（不在的跳过并记日志）。"""
        out = []
        for job_id in ids:
            found = await _JOBS.get(self._service.storage.documents, scope, job_id)
            if found is None:
                logger.warning("会诊的派工 %s 不见了", job_id)
                continue
            out.append(found)
        return out

    async def _participants(self, scope: Scope, consult: Consult, doc: Document) -> None:
        """参与者阶段：先处理卡住的，全部到终态后派比对或收场。"""
        jobs = await self._jobs(scope, consult.participant_job_ids)
        blocked = [j for j, _ in jobs if j.state == "blocked"]
        if blocked:
            needs: dict[str, str] = {**consult.needs_by_job}
            needs.update({str(j.id): j.blocker or "" for j in blocked})
            if needs != consult.needs_by_job:
                # 卡点说明可能出自外部内容（读过网页的派工卡点标外部）：会诊标签随之收紧
                label = _label(doc.label, [d.label for j, d in jobs if j.state == "blocked"])
                await _CONSULTS.write(self._service.storage, scope,
                                      _with(consult, needs_by_job=needs), label=label,
                                      expected_version=doc.version)
            for job in blocked:
                await self._cancel(scope, job.id)
            return
        if any(j.state not in TERMINAL for j, _ in jobs):
            return
        await self._after_participants(scope, consult, doc, jobs)

    async def _cancel(self, scope: Scope, job_id: JobId) -> None:
        """取消卡住的参与派工；别处已经让它到了终态就算了。"""
        try:
            await self._service.cancel(scope, job_id)
        except ConflictError:
            logger.info("参与派工 %s 已到终态，不用取消", job_id)

    async def _after_participants(self, scope: Scope, consult: Consult, doc: Document,
                                  jobs: list[tuple[Job, Document]]) -> None:
        """全部参与者到终态：全被主人取消 → 取消；交回 ≥2 份 → 派比对；不足 → 失败。"""
        done = [(j, d) for j, d in jobs if j.state == "accepted"]
        by_owner = [j for j, _ in jobs if j.state == "cancelled" and j.id not in consult.needs_by_job]
        if len(by_owner) == len(jobs):
            await _CONSULTS.write(self._service.storage, scope,
                                  consult.finish("cancelled", at=self._clock()), label=doc.label,
                                  expected_version=doc.version)
            return
        if len(done) >= 2:
            await self._dispatch_compare(scope, consult, doc, done)
        else:
            await self._insufficient(scope, consult, doc, len(done))

    def _compare_job(self, consult: Consult, relay: list[Job], state: str) -> Job:
        """比对派工（``state`` 为 queued，或不足时直接 failed）。"""
        names = [self._name(j.artisan_id) for j in relay]
        now = self._clock()
        failed = state == "failed"
        return Job(
            id=JobId(f"job_{ULID()}"), artisan_id=COMPARE_ARTISAN,
            brief=compare_brief(consult.question, names), inputs=(),
            relay_from=tuple(j.id for j in relay), commission_id=consult.commission_id,
            matter_id=consult.matter_id, expected=("md",), required_sections=COMPARE_SECTIONS,
            state=state, attempt=1, rejections=0, artifacts=(), blocker=None,  # type: ignore[arg-type]
            reason_code="consult_insufficient" if failed else None, feedback=None,
            created_at=now, updated_at=now, consult_id=consult.id, consult_role="compare")

    def _name(self, artisan_id: str) -> str:
        """匠人的名字；名册里没有了就用 id。"""
        try:
            return self._service.card(artisan_id).name
        except NotFoundError:
            return artisan_id

    async def _dispatch_compare(self, scope: Scope, consult: Consult, doc: Document,
                                done: list[tuple[Job, Document]]) -> None:
        """一个事务里写比对派工并把会诊改成 comparing。"""
        label = _label(doc.label, [d.label for _, d in done])
        job = self._compare_job(consult, [j for j, _ in done], "queued")
        await _CONSULTS.write(self._service.storage, scope,
                              _with(consult, state="comparing", compare_job_id=job.id),
                              label=doc.label, expected_version=doc.version,
                              jobs=[(job, label, None, None)])
        self._service.kick(scope)

    async def _insufficient(self, scope: Scope, consult: Consult, doc: Document, n: int) -> None:
        """交回的不足 2 份：写一件直接失败的比对派工，会诊失败。"""
        job = self._compare_job(consult, [], "failed")
        failed = ("workshop.JobFailed", JobFailed(job_id=job.id, reason_code="consult_insufficient",
                                                  alternatives=[
            f"只交回了 {n} 份结论：改派这位匠人单独做", "换几位匠人重新会诊"]))
        await _CONSULTS.write(
            self._service.storage, scope,
            consult.finish("failed", at=self._clock(), compare_job_id=job.id), label=doc.label,
            expected_version=doc.version, jobs=[(job, doc.label, None, failed)],
            event=_concluded(consult.id, "failed", 0, 0, []))

    async def _compare_done(self, scope: Scope, consult: Consult, doc: Document) -> None:
        """比对阶段：比对派工收了就出结论，失败就失败，取消就取消。"""
        assert consult.compare_job_id is not None
        found = await _JOBS.get(self._service.storage.documents, scope, consult.compare_job_id)
        if found is None or found[0].state not in TERMINAL:
            return
        job = found[0]
        now = self._clock()
        if job.state == "cancelled":
            await _CONSULTS.write(self._service.storage, scope, consult.finish("cancelled", at=now),
                                  label=doc.label, expected_version=doc.version)
            return
        if job.state == "failed":
            await _CONSULTS.write(self._service.storage, scope, consult.finish("failed", at=now),
                                  label=doc.label, expected_version=doc.version,
                                  event=_concluded(consult.id, "failed", 0, 0, []))
            return
        await self._conclude(scope, consult, doc, job)

    async def _conclude(self, scope: Scope, consult: Consult, doc: Document, job: Job) -> None:
        """读比对报告，写结论、一致与分歧，发 ``ConsultConcluded``。"""
        try:
            compare, compare_label = await self._compare_text(scope, job)
        except NotFoundError:
            logger.warning("会诊 %s 的比对报告读不到（成果已删？），会诊记失败", consult.id)
            await _CONSULTS.write(self._service.storage, scope,
                                  consult.finish("failed", at=self._clock()), label=doc.label,
                                  expected_version=doc.version,
                                  event=_concluded(consult.id, "failed", 0, 0, []))
            return
        parsed = parse_compare(blocks("md", compare))
        agreements, disagreements = parsed.real("一致的"), parsed.real("分歧")
        done = consult.finish("concluded", at=self._clock(), conclusion=compose_conclusion(parsed),
                              agreements=tuple(agreements), disagreements=tuple(disagreements))
        status = await consult_status(self._service, scope, consult.id)
        # 结论、一致与分歧取自比对报告：会诊标签取它与比对成果里最严的（参与者联网过就是外部）
        # 资料库没交回标签按来路不明，当外部算
        label = _label(doc.label, [compare_label or Label(doc.label.compartment, "external")])
        await _CONSULTS.write(self._service.storage, scope, done, label=label,
                              expected_version=doc.version,
                              event=_concluded(consult.id, "concluded", len(agreements),
                                               len(disagreements), list(status.artifact_ids)))

    async def _compare_text(self, scope: Scope, job: Job) -> tuple[bytes, Label | None]:
        """比对派工交的那份 md（验收已保证恰好一份）与它的标签（资料库没交回为 ``None``）；
        读不到抛 ``NotFoundError``。"""
        for artifact_id in job.artifacts:
            info = await self._artifacts.artifact(scope, artifact_id)
            if info.content_type == "text/markdown":
                content = await self._vault.get(scope, info.file_id)
                return content.data, content.label
        raise NotFoundError(f"比对派工 {job.id} 没有 md 成果")


def _with(consult: Consult, **changes: object) -> Consult:
    """改几个字段（不走到终态）。"""
    from dataclasses import replace

    return replace(consult, **changes)  # type: ignore[arg-type]


def _label(base: Label, labels: list[Label]) -> Label:
    """比对派工的标签：会诊与交回结论的参与派工里最严的。"""
    return strictest([base, *labels], compartment=base.compartment)


def _concluded(consult_id: str, state: str, agreements: int, disagreements: int,
               artifact_ids: list[str]) -> tuple[str, ConsultConcluded]:
    """``ConsultConcluded`` 事件。"""
    return ("workshop.ConsultConcluded", ConsultConcluded(
        consult_id=consult_id, state=state, agreements=agreements,  # type: ignore[arg-type]
        disagreements=disagreements, artifact_ids=artifact_ids))
