"""工坊应用层的端口：执行器（真正让匠人干活的那一层）与匠人名册。"""

from __future__ import annotations

from dataclasses import dataclass, field
from typing import TYPE_CHECKING, Any, Protocol

if TYPE_CHECKING:
    from collections.abc import Mapping, Sequence
    from datetime import datetime

    from server.contexts.workshop.api import ArtisanInfo, JobId, WebTool
    from server.kernel.connectors.sources import Observation
    from server.kernel.models.ports import UsagePurpose
    from server.kernel.scope import Label, Scope


@dataclass(frozen=True)
class JobInput:
    """交给匠人的一份只读输入：主人的文件，或上游派工的成果。"""

    name: str
    content_type: str
    data: bytes
    relay_from: str | None
    """来自哪件上游派工（``job_id``）；主人的文件为 ``None``。"""


@dataclass(frozen=True)
class RunRequest:
    """让匠人干一次活：要求、输入、期望成果与上次验收的意见。"""

    job_id: JobId
    attempt: int
    artisan_id: str
    brief: str
    inputs: tuple[JobInput, ...]
    expected: tuple[str, ...]
    required_sections: tuple[str, ...]
    feedback: str | None
    commission_id: str | None
    input_labels: tuple[Label, ...]
    scope: Scope
    """匠人的作用域（执行者是这位匠人）。"""
    tools: tuple[WebTool, ...] = ()
    """这次能经内核代理用的联网工具（第 3 波 N7）；空 = 不联网。"""


@dataclass(frozen=True)
class RunResult:
    """匠人一次干活的结果：交付清单与文件，或说明卡在哪里。"""

    manifest: bytes | None
    files: Mapping[str, bytes]
    needs: str | None
    """非空表示卡住了，要主人补什么（一句话）。"""
    sources: Mapping[str, datetime] = field(default_factory=dict)
    """来源账本里真搜到或读到的网址 → 时间（第 3 波 N7）；``findings.json`` 按它验收。"""
    touched_external: bool = False
    """联网工具交回过外部内容：成果标签并上外部（契约稿第 9.2 节）。"""


class ConsultViews(Protocol):
    """会诊的 HTTP 视图（``GET /v2/workshop/consults/{id}``，契约稿第 13.1 节）。"""

    async def consult_view(self, scope: Scope, consult_id: str) -> dict[str, Any]:
        """``{consult_id, question, state, artisan_ids, conclusion, agreements, disagreements,
        artifact_ids}``；没有（或不是本主人的）抛 ``NotFoundError``。"""
        ...


class WebPageReader(Protocol):
    """读一个网页并交回页面里的链接（匠人联网代理用；``GatedWebReader`` 结构性满足）。"""

    async def read_page(self, scope: Scope, url: str, *, purpose: UsagePurpose,
                        labels: Sequence[Label] | None = None) -> tuple[Observation, tuple[str, ...]]:
        """读 ``url``；交回观测与页面里的链接（绝对化的 http(s) 网址，至多 50 个）。"""
        ...


class JobExecutor(Protocol):
    """执行器：在沙盒里让匠人把一件活干一遍。"""

    async def run(self, request: RunRequest) -> RunResult:
        """干一遍；被取消时先关掉沙盒再抛 ``CancelledError``。"""
        ...


class ArtisanRoster(Protocol):
    """匠人名册。"""

    def artisans(self) -> list[ArtisanInfo]:
        """现有的全部匠人。"""
        ...
