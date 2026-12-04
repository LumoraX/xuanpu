"""费工夫的查证派调研匠人（设计稿第 5.3 节；契约稿第 9.2 节）。

派工：``WorkshopApi.dispatch(JobSpec(artisan_id="researcher", brief=清洗过的交代, commission_id, matter_id,
labels=本轮标签, tools=("web_search","web_read")))``；查证记 ``depth=research``、``job_id``、转 ``running``，
发 ``InquiryProgressed(step="dispatched")``。

回来（订阅 ``workshop.JobAccepted``/``JobFailed``，按 ``job_id`` 找查证）：通过 → 在成果里按名字找
``findings.json``（形状冻结在契约稿第 9.2 节，本线自己写一份同形状的读模型，不 import 工坊领域层），每条
经命令总线 ``memory.record`` 记成待核实，按 ``value_key`` 与来源域名算「两处说法一致」；``not_found`` 不记
进记忆。没有这份成果或 ``version != 1`` → 只记一条「调研报告：<名字>」、出处指向报告成果，记 WARNING。
失败 → ``failed``。回报走 L8 已有的匠人回报路径，本线不另发话。
"""

from __future__ import annotations

import json
import logging
from dataclasses import replace
from datetime import datetime  # noqa: TC003 —— pydantic 运行时需要
from typing import TYPE_CHECKING, Literal

from pydantic import BaseModel, ConfigDict, Field, ValidationError

from server.contexts.steward.inquiry.adapters import documents as store
from server.contexts.steward.inquiry.application.background import bus_recorder
from server.contexts.steward.inquiry.application.check import record_payload
from server.contexts.steward.inquiry.application.deps import BUTLER
from server.contexts.steward.inquiry.application.run import resolved_event
from server.contexts.steward.inquiry.domain import model as m
from server.contexts.steward.inquiry.domain.sources import agreeing, domain_of
from server.contexts.workshop.api import JobSpec

if TYPE_CHECKING:
    from collections.abc import Callable, Sequence

    from server.contexts.steward.inquiry.application.deps import InquiryDeps
    from server.contexts.vault.api import VaultApi, VaultArtifacts
    from server.contexts.workshop.api import WorkshopApi
    from server.kernel.commands import CommandBus
    from server.kernel.events.envelope import EventEnvelope
    from server.kernel.scope import Label, Scope

_log = logging.getLogger(__name__)
RESEARCHER = "researcher"
"""调研匠人的 id（契约稿第 17 节 N7-1）。"""
FINDINGS_NAME = "findings.json"
TOOLS: tuple[Literal["web_search", "web_read"], ...] = ("web_search", "web_read")


class FindingRow(BaseModel):
    """``findings.json`` 里的一条（契约稿第 9.2 节，严格）。"""

    model_config = ConfigDict(extra="forbid")

    statement: str = Field(max_length=200)
    value_key: str | None = Field(None, max_length=40)
    url: str
    host: str
    title: str = Field(max_length=80)
    fetched_at: datetime
    trust: Literal["external"]


class FindingsDoc(BaseModel):
    """``findings.json`` 第 1 版。"""

    model_config = ConfigDict(extra="forbid")

    version: Literal[1]
    question: str = Field(max_length=200)
    findings: list[FindingRow] = Field(max_length=50)
    not_found: list[str] = Field(default_factory=list, max_length=20)


class Research:
    """派调研匠人与收它的成果。"""

    def __init__(self, deps: InquiryDeps, *, workshop: Callable[[], WorkshopApi],
                 vault: Callable[[], VaultApi], artifacts: Callable[[], VaultArtifacts | None],
                 bus: Callable[[], CommandBus]) -> None:
        """注入共用依赖、工坊、资料库（成果目录没接时为 None）与命令总线。"""
        self._d = deps
        self._workshop = workshop
        self._vault = vault
        self._artifacts = artifacts
        self._bus = bus

    async def dispatch(self, scope: Scope, inquiry_id: str, *, brief: str,
                       commission_id: str, matter_id: str | None,
                       labels: Sequence[Label]) -> m.Inquiry | None:
        """派工、把查证转成 running 并记下派工号。

        Raises:
            ValueError: 调研匠人的名片上没有联网工具（N7 之前的名册）。
            PlatformError: 工坊拒绝派工。
        """
        def begin(cur: m.Inquiry) -> m.Inquiry | None:
            """还开着的先转 running（派工前认领：别处已动过它就不派）。"""
            if cur.state != "open":
                return None
            return replace(m.start(cur), depth="research", purpose="owner_task",
                           commission_id=commission_id)

        claimed = await store.update(self._d.storage(), scope, inquiry_id, begin)
        if claimed is None:
            return None
        job_id = await self._workshop().dispatch(scope, JobSpec(
            artisan_id=RESEARCHER, brief=brief, commission_id=commission_id,
            matter_id=matter_id, labels=tuple(labels), tools=TOOLS))
        return await store.update(
            self._d.storage(), scope, inquiry_id,
            lambda cur: replace(cur, job_id=str(job_id)) if cur.state == "running" else None,
            events=lambda i: [("steward.InquiryProgressed",
                               {"inquiry_id": i.id, "step": "dispatched", "count": 1})])

    async def on_job(self, envelope: EventEnvelope) -> None:
        """派工通过或失败：按派工号找查证收尾。"""
        job_id = str(envelope.payload["job_id"])
        scope = (await self._d.system(envelope.owner_id)).as_actor(BUTLER)
        found = await store.query(self._d.storage().documents, scope, where={"job_id": job_id})
        live = [i for i in found if i.state == "running"]
        if not live:
            return
        inq = live[0]
        if envelope.type == "workshop.JobFailed":
            await store.update(self._d.storage(), scope, inq.id,
                               lambda cur: m.fail(cur, self._d.clock())
                               if cur.state == "running" else None)
            return
        artifact_ids = [str(a) for a in envelope.payload["artifact_ids"]]
        findings = await self._findings(scope, inq, artifact_ids)
        await self._resolve(scope, inq.id, findings)

    async def _findings(self, scope: Scope, inq: m.Inquiry,
                        artifact_ids: list[str]) -> tuple[m.Finding, ...]:
        """读 ``findings.json`` 逐条记成待核实；没有（或版本不认识）只记一条调研报告。"""
        doc, report = await self._read(scope, artifact_ids)
        record = bus_recorder(self._bus, scope, f"inquiry:{inq.id}:{inq.job_id}")
        if doc is None:
            name, ref = report if report is not None else ("调研报告", inq.job_id or "")
            aid = await record(record_payload(inq, ref, f"调研报告：{name}"))
            now = self._d.clock()
            return (m.Finding(f"调研报告：{name}", None, aid,
                              m.Source(name, ref, "workshop", now)),)
        out: list[m.Finding] = []
        for row in doc.findings:
            aid = await record(record_payload(inq, row.url, row.statement))
            out.append(m.Finding(row.statement, row.value_key, aid,
                                 m.Source(domain_of(row.host), row.url, domain_of(row.host),
                                          row.fetched_at)))
        return tuple(out)

    async def _read(self, scope: Scope, artifact_ids: list[str]
                    ) -> tuple[FindingsDoc | None, tuple[str, str] | None]:
        """按名字找 ``findings.json`` 读出；另交回第一份别的成果（报告）的（名字，id）。"""
        doc: FindingsDoc | None = None
        report: tuple[str, str] | None = None
        artifacts = self._artifacts()
        if artifacts is None:
            _log.warning("组合根里没有成果目录，读不了 findings.json，当作没有")
            return None, None
        for aid in artifact_ids:
            info = await artifacts.artifact(scope, aid)
            if info.name != FINDINGS_NAME:
                report = report or (info.name[:80], aid)
                continue
            content = await self._vault().get(scope, info.file_id, version=info.version)
            doc = _parse(content.data)
        return doc, report

    async def _resolve(self, scope: Scope, inquiry_id: str,
                       findings: tuple[m.Finding, ...]) -> None:
        """收尾：resolved，同一事务发 ``InquiryResolved``。"""
        now = self._d.clock()

        def change(cur: m.Inquiry) -> m.Inquiry | None:
            """还在跑的才收尾。"""
            if cur.state != "running":
                return None
            return m.resolve(cur, findings=findings, agreeing=agreeing(findings),
                             searches=0, reads=0, now=now)

        await store.update(self._d.storage(), scope, inquiry_id, change,
                           events=lambda i: [resolved_event(i)])


def _parse(data: bytes) -> FindingsDoc | None:
    """读第 1 版；不是、或不合形状记 WARNING 当作没有（不猜字段）。"""
    try:
        raw = json.loads(data)
    except ValueError:
        _log.warning("findings.json 不是 JSON，当作没有")
        return None
    if not isinstance(raw, dict) or raw.get("version") != 1:
        _log.warning("findings.json 的版本不认识，当作没有")
        return None
    try:
        return FindingsDoc.model_validate(raw)
    except ValidationError as exc:
        _log.warning("findings.json 不合第 1 版的形状（%d 处错），当作没有", exc.error_count())
        return None


__all__ = ["FINDINGS_NAME", "RESEARCHER", "TOOLS", "FindingsDoc", "Research"]
