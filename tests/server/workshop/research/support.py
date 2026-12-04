"""N7 测试共用：脚本化搜索、带链接的假读网页器、按工具驱动的执行器、造一套联网工具。"""

from __future__ import annotations

from dataclasses import dataclass, field
from datetime import UTC, datetime
from typing import TYPE_CHECKING, Any

from server.contexts.workshop.adapters.web_tools import (
    ArtisanWebTools,
    ScrubIncomplete,
    WebToolLimits,
    WebToolsFactory,
)
from server.contexts.workshop.application.ports import RunRequest
from server.contexts.workshop.domain.search_terms import ScrubPolicy
from server.kernel.connectors.sources import Observation
from server.kernel.errors import PermissionDeniedError
from server.kernel.gate.ports import EffectClass, GateRequest, Origin
from server.kernel.scope import Actor, Label
from tests.fakes.scope import scope_for
from tests.fakes.web import FakeWebReader

if TYPE_CHECKING:
    from collections.abc import Awaitable, Callable, Mapping, Sequence

    import taifeng

    from server.contexts.workshop.application.ports import RunResult
    from server.kernel.gate.ports import Gate
    from server.kernel.models.ports import UsagePurpose
    from server.kernel.scope import Scope

T1 = datetime(2026, 12, 3, 8, tzinfo=UTC)
A = scope_for("own_a")
ARTISAN = A.as_actor(Actor("artisan", "researcher"))
OWNER_LABEL = Label(A.compartment, "owner")
EXTERNAL = Label(A.compartment, "external")


def obs(url: str, text: str, at: datetime = T1) -> Observation:
    """一条外部观测。"""
    return Observation("web", url[-8:], "page", text, url, at, EXTERNAL)


class ScriptedSearch:
    """脚本化的 ``WebSearch``：按查询交回预设结果；给了闸门就像 L5 那样先过闸（拒抛权限错误）。"""

    def __init__(self, results: Mapping[str, list[Observation]] | None = None, *,
                 gate: Gate | None = None) -> None:
        """记下脚本与闸门。"""
        self.results = dict(results or {})
        self.gate = gate
        self.queries: list[str] = []

    async def search(self, scope: Scope, query: str, *, purpose: UsagePurpose,
                     labels: Sequence[Label] | None = None) -> list[Observation]:
        """先过闸，再出网（记进 ``queries``）。"""
        if self.gate is not None:
            given = tuple(labels or ())
            external = any(label.trust == "external" for label in given)
            decision = await self.gate.decide(GateRequest(
                scope=scope, effect=EffectClass.SEARCH, action="connections.search.model.query",
                target=None, input_labels=given,
                origin=Origin.EXTERNAL_DERIVED if external else Origin.BUTLER_DRAFTED,
                summary="联网搜索", change="none", purpose=purpose))
            if decision.verdict != "allow":
                raise PermissionDeniedError(decision.reason)
        self.queries.append(query)
        return list(self.results.get(query, []))


class LinkedReader:
    """``WebPageReader`` 的假实现：转给 ``FakeWebReader``，链接按网址预设。"""

    def __init__(self, pages: Mapping[str, Observation], links: Mapping[str, tuple[str, ...]]
                 | None = None, *, gate: Gate | None = None) -> None:
        """页面、链接与（可选的）闸门。"""
        self.fake = FakeWebReader(pages, gate=gate)
        self.links = dict(links or {})

    @property
    def reads(self) -> list[str]:
        """真去读过的网址。"""
        return self.fake.reads

    async def read_page(self, scope: Scope, url: str, *, purpose: UsagePurpose,
                        labels: Sequence[Label] | None = None) -> tuple[Observation, tuple[str, ...]]:
        """读一页并交回预设的链接。"""
        page = await self.fake.read(scope, url, purpose=purpose, labels=labels)
        return page, self.links.get(url, ())


@dataclass
class Net:
    """一套假外网：搜索、读网页与人名。"""

    search: ScriptedSearch = field(default_factory=ScriptedSearch)
    reader: LinkedReader = field(default_factory=lambda: LinkedReader({}))
    people: list[str] = field(default_factory=list)
    owner_names: list[str] = field(default_factory=list)
    private_values: list[str] = field(default_factory=list)
    incomplete: bool = False

    def factory(self, *, search_per_job: int = 8, read_per_job: int = 12) -> WebToolsFactory:
        """按这套外网造联网工具工厂（清洗依据取自 ``people`` 等字段；``incomplete`` 时取不全）。"""
        async def policy(scope: Scope, owner_text: str) -> ScrubPolicy:
            """这次的清洗依据。"""
            if self.incomplete:
                raise ScrubIncomplete("取不全")
            return ScrubPolicy(owner_text=owner_text, known_people=list(self.people),
                               owner_names=list(self.owner_names),
                               private_values=list(self.private_values))

        return WebToolsFactory(search=lambda: self.search, reader=lambda: self.reader,
                               policy=policy, limits=WebToolLimits(search_per_job, read_per_job,
                                                                   8000))


def request(brief: str = "查一下宁拓储能去年的营收", *, tools: tuple[Any, ...] = (
        "web_search", "web_read"), labels: tuple[Label, ...] = (OWNER_LABEL,)) -> RunRequest:
    """一次带联网工具的尝试。"""
    return RunRequest("job_1", 1, "researcher", brief, (), ("md",), (), None,  # type: ignore[arg-type]
                      "c1", labels, ARTISAN, tools=tools)


async def call(tools: ArtisanWebTools, name: str, **args: Any) -> taifeng.ToolResult:
    """调一件工具（不经引擎）。"""
    handler = {"web_search": tools.web_search, "web_read": tools.web_read}[name]
    return await handler(args, None)  # type: ignore[arg-type]


class ToolDrivenExecutor:
    """「脚本化的匠人」：每次尝试造一套联网工具，按脚本调工具，再交回结果并带上账本。"""

    def __init__(self, factory: WebToolsFactory,
                 script: Callable[[ArtisanWebTools, RunRequest], Awaitable[RunResult]]) -> None:
        """工具工厂与脚本。"""
        self.factory = factory
        self.script = script
        self.tools: list[ArtisanWebTools] = []

    async def run(self, req: RunRequest) -> RunResult:
        """照脚本干一遍。"""
        from dataclasses import replace

        tools = self.factory.for_request(req)
        self.tools.append(tools)
        result = await self.script(tools, req)
        return replace(result, sources=tools.sources(), touched_external=tools.touched_external)


def finding(url: str, at: datetime = T1, **changes: Any) -> dict[str, Any]:
    """``findings.json`` 里的一条。"""
    from urllib.parse import urlsplit

    item = {"statement": "宁拓储能 2025 年营收 12.3 亿元", "value_key": "营收=12.3亿", "url": url,
            "host": urlsplit(url).hostname, "title": "宁拓", "fetched_at": at.isoformat(),
            "trust": "external"}
    return {**item, **changes}


def research_delivery(items: list[dict[str, Any]], *, cited: Sequence[str] = (),
                      report_name: str = "报告.md") -> RunResult:
    """一份调研交付：三节齐全的报告（出处列 ``cited``）加 ``findings.json``。"""
    import json

    from tests.server.workshop.support import deliver

    sources = "\n".join(f"[{i}] {url}" for i, url in enumerate(cited, 1)) or "无"
    report = f"# 结论\n营收 12.3 亿\n# 发现\n- 营收 [1]\n# 出处\n{sources}\n".encode()
    findings = json.dumps({"version": 1, "question": "宁拓营收", "findings": items,
                           "not_found": []}, ensure_ascii=False).encode()
    return deliver((report_name, "md", report), ("findings.json", "json", findings))


def participant_md(conclusion: str) -> bytes:
    """参与者的报告：三节。"""
    return f"# 结论\n{conclusion}\n# 依据\n看了材料\n# 拿不准的\n无\n".encode()


def compare_md(names: Sequence[str], conclusions: Sequence[str], *,
               splits: Sequence[str] | None = None, agree: Sequence[str] = ("无",),
               summary: str = "两位看法不同") -> tuple[str, bytes]:
    """比对报告与它该叫的文件名；缺省一条分歧，点到前两位。"""
    from server.contexts.workshop.domain.consult import compare_file_name

    if splits is None:
        splits = [f"【{names[0]}】认为有利，【{names[1]}】认为不利"]
    each = "\n".join(f"- 【{n}】{c}" for n, c in zip(names, conclusions, strict=True))
    text = (f"# 比对结论\n{summary}\n# 各自的结论\n{each}\n# 一致的\n"
            + "\n".join(f"- {a}" for a in agree) + "\n# 分歧\n"
            + "\n".join(f"- {s}" for s in splits) + "\n")
    k = 0 if list(splits) == ["无"] else len(splits)
    return compare_file_name(k), text.encode()


class ConsultExecutor:
    """会诊用的脚本化执行器：参与者按匠人交结论（或给定的结果），比对按输入照规则写（或给定的结果）。"""

    def __init__(self, conclusions: Mapping[str, str | RunResult], *,
                 compare: list[RunResult] | None = None,
                 default: RunResult | None = None) -> None:
        """``conclusions``：匠人 id → 结论原文或整份结果；``compare``：依次交的比对结果（用完按规则写）。"""
        self.conclusions = dict(conclusions)
        self.compare = list(compare or [])
        self.default = default
        self.requests: list[RunRequest] = []

    async def run(self, req: RunRequest) -> RunResult:
        """按派工的必有章节分辨参与者与比对。"""
        import re

        from server.contexts.workshop.domain.consult import COMPARE_SECTIONS, PARTICIPANT_SECTIONS
        from tests.server.workshop.support import deliver

        self.requests.append(req)
        if req.required_sections == PARTICIPANT_SECTIONS:
            given = self.conclusions[req.artisan_id]
            if not isinstance(given, str):
                return given
            if not req.tools:
                return deliver(("结论.md", "md", participant_md(given)))
            empty = (b'{"version": 1, "question": "q", "findings": [], "not_found": ["\xe6\x97\xa0"]}')
            return deliver(("结论.md", "md", participant_md(given)),
                           ("findings.json", "json", empty))
        if req.required_sections == COMPARE_SECTIONS:
            if self.compare:
                return self.compare.pop(0)
            reports = [i for i in req.inputs if i.content_type == "text/markdown"]
            names = re.findall(r"【([^【】]+)】", req.brief)[:len(reports)]
            texts = [i.data.decode().split("\n")[1] for i in reports]
            name, data = compare_md(names, texts)
            return deliver((name, "md", data))
        assert self.default is not None, f"没有脚本：{req.brief}"
        return self.default
