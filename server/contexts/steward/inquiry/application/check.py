"""快查核心（设计稿第 5.3、5.4、5.7 节）：搜 → 读 → 抽取 → 记成待核实。

一次查证至多搜 ``max_searches`` 次、读 ``max_reads`` 页、抽取同样次数；总时长到了就取消没做完的读页
与抽取，用已经抽出来的收尾。每条搜索词经 ``ScrubbedSearch``（清洗后空了就跳过、不算一次）；读网页被拒
（``WebReadRefused``）记原因、跳过；没接读网页（N7 之前）就用搜索结果的摘要当这一页。

相关的每条经调用方给的 ``Recorder`` 记进记忆（当轮走 ``TurnHandle.run``，后台走命令总线，都是
``memory.record``、``provenance="pending"``、``source_kind="observation"``、``source_ref=网址``、外部标签）。
记不进去（被闸门拒、记忆拒收）记 WARNING，这条发现照样列出，只是没有断言号。
"""

from __future__ import annotations

import logging
from collections import Counter
from dataclasses import dataclass, field
from typing import TYPE_CHECKING, Any

import anyio

from server.contexts.steward.inquiry.domain.gaps import is_org_name
from server.contexts.steward.inquiry.domain.model import Finding, Source
from server.contexts.steward.inquiry.domain.sources import agreeing, domain_of
from server.kernel.connectors.sources import SearchUnavailable
from server.kernel.connectors.web import WebReadRefused
from server.kernel.errors import PlatformError

if TYPE_CHECKING:
    from collections.abc import Awaitable, Callable, Sequence

    from server.contexts.steward.domain.search_terms import ScrubPolicy
    from server.contexts.steward.inquiry.application.extract import Extracted, PageExtractor
    from server.contexts.steward.inquiry.application.search import ScrubbedSearch
    from server.contexts.steward.inquiry.domain.model import Inquiry
    from server.kernel.connectors.sources import Observation
    from server.kernel.connectors.web import WebReader
    from server.kernel.models.ports import UsagePurpose
    from server.kernel.scope import Label, Scope

_log = logging.getLogger(__name__)

type Recorder = Callable[[dict[str, Any]], Awaitable[str | None]]
"""记一条待核实：``memory.record`` 的入参 → 断言号（没记成为 None）。"""


@dataclass(frozen=True)
class CheckLimits:
    """一次查证的上限。"""

    max_searches: int
    max_reads: int
    timeout: float


@dataclass
class CheckRun:
    """一次快查的结果：发现、用了几次、清洗删了几处、搜索用不了的原因。"""

    findings: list[Finding] = field(default_factory=list)
    searches: int = 0
    reads: int = 0
    extractions: int = 0
    scrubbed: Counter[str] = field(default_factory=Counter)
    refused: Counter[str] = field(default_factory=Counter)
    unavailable: str | None = None
    timed_out: bool = False
    keys: list[str | None] = field(default_factory=list)

    @property
    def agreeing(self) -> int:
        """「说法一致」的处数。"""
        return agreeing(self.findings)

    @property
    def assertion_ids(self) -> list[str]:
        """记进记忆的断言号。"""
        return [f.assertion_id for f in self.findings if f.assertion_id]


@dataclass
class _Pages:
    """搜与读的中间结果：读到的页面、抽出来的说法。"""

    urls: list[str] = field(default_factory=list)
    hits: dict[str, Observation] = field(default_factory=dict)
    extracted: list[tuple[Observation, Extracted]] = field(default_factory=list)


class Checker:
    """搜 → 读 → 抽取 → 记。"""

    def __init__(self, *, search: ScrubbedSearch, reader: Callable[[], WebReader | None],
                 extractor: PageExtractor) -> None:
        """注入清洗过的搜索、取读网页端口的函数（没接为 None）与抽取器。"""
        self._search = search
        self._reader = reader
        self._extractor = extractor

    async def run(self, scope: Scope, inq: Inquiry, policy: ScrubPolicy, *,
                  purpose: UsagePurpose, commission_id: str | None, labels: Sequence[Label],
                  limits: CheckLimits,
                  record: Callable[[dict[str, Any]], Awaitable[str | None]] | None,
                  on_page: Callable[[Observation], object] | None = None) -> CheckRun:
        """跑一次；到时取消没做完的，用已抽出来的收尾。"""
        run = CheckRun()
        pages = _Pages()
        with anyio.move_on_after(limits.timeout) as cancel:
            await self._gather(scope, inq, policy, run, pages, purpose=purpose, labels=labels,
                               limits=limits, on_page=on_page, commission_id=commission_id)
        run.timed_out = cancel.cancelled_caught
        for page, out in pages.extracted:
            if out.relevant:
                run.keys.append(out.value_key)
                aid = await _record(record, inq, page, out)
                run.findings.append(Finding(out.statement, out.value_key, aid, _source(page)))
        return run

    async def _gather(self, scope: Scope, inq: Inquiry, policy: ScrubPolicy, run: CheckRun,
                      pages: _Pages, *, purpose: UsagePurpose, labels: Sequence[Label],
                      limits: CheckLimits, on_page: Callable[[Observation], object] | None,
                      commission_id: str | None) -> None:
        """搜、读、抽取（在超时范围里）。"""
        for term in inq.terms:
            if run.searches >= limits.max_searches:
                break
            try:
                cleaned, found = await self._search.search(scope, term, policy, purpose=purpose,
                                                           labels=labels)
            except SearchUnavailable as exc:
                run.unavailable = exc.reason
                break
            run.scrubbed.update(cleaned.removed)
            if not cleaned.query:
                continue
            run.searches += 1
            for obs in found:
                if obs.ref and obs.ref not in pages.hits:
                    pages.hits[obs.ref] = obs
                    pages.urls.append(obs.ref)
        for url in pages.urls[:limits.max_reads]:
            page = await self._read(scope, url, pages.hits[url], run, purpose=purpose,
                                    labels=labels)
            if page is None:
                continue
            if on_page is not None:
                on_page(page)
            run.extractions += 1
            out = await self._extractor.extract(scope, inq.question, page, purpose=purpose,
                                                commission_id=commission_id)
            if out is not None:
                pages.extracted.append((page, out))

    async def _read(self, scope: Scope, url: str, hit: Observation, run: CheckRun, *,
                    purpose: UsagePurpose, labels: Sequence[Label]) -> Observation | None:
        """读一页；没接读网页用搜索结果的摘要；被拒记原因、跳过。"""
        reader = self._reader()
        run.reads += 1
        if reader is None:
            return hit
        try:
            return await reader.read(scope, url, purpose=purpose, labels=labels)
        except WebReadRefused as exc:
            run.refused[exc.reason] += 1
            return None


def _source(page: Observation) -> Source:
    """一页的出处：标题取种类与域名（页面的标题出自外面，不进本线的文字）。"""
    domain = domain_of(page.ref)
    return Source(title=domain, url=page.ref, domain=domain, fetched_at=page.fetched_at)


def subject_fields(inq: Inquiry) -> dict[str, Any]:
    """记忆的主语：优先采用查证明确的实体种类；像组织名的按组织；其余显式标明种类。"""
    if not inq.subject:
        return {"subject": inq.question[:40], "subject_kind": "matter"}
    if inq.subject_kind:
        return {"subject": inq.subject, "subject_kind": inq.subject_kind}
    if is_org_name(inq.subject):
        return {"subject": inq.subject, "subject_kind": "organization"}
    return {"subject": inq.subject, "subject_kind": "person"}


def record_payload(inq: Inquiry, url: str, statement: str) -> dict[str, Any]:
    """一条发现 → ``memory.record`` 的入参（待核实、观测、出处是网址）。"""
    return {**subject_fields(inq), "predicate": inq.aspect or "查证", "value": statement,
            "provenance": "pending", "source_kind": "observation", "source_ref": url}


async def _record(record: Callable[[dict[str, Any]], Awaitable[str | None]] | None,
                  inq: Inquiry, page: Observation, out: Extracted) -> str | None:
    """记一条；记不成记 WARNING（只带错误码），交回 None。"""
    if record is None:
        return None
    try:
        return await record(record_payload(inq, page.ref, out.statement))
    except PlatformError as exc:
        _log.warning("查证 %s 的一条发现没记进记忆（%s）", inq.id, exc.code)
        return None


__all__ = ["CheckLimits", "CheckRun", "Checker", "Recorder", "record_payload", "subject_fields"]
