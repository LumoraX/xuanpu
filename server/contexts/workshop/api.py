"""工坊上下文（匠人派工）的公开协议与值类型（规范第 7.7 节）。"""

from __future__ import annotations

from dataclasses import dataclass
from typing import TYPE_CHECKING, Literal, NewType, Protocol

if TYPE_CHECKING:
    from server.kernel.scope import Label, Scope

JobId = NewType("JobId", str)
"""一次派工的 id。"""

WebTool = Literal["web_search", "web_read"]
"""匠人在沙盒里能经内核代理用的联网工具（契约稿第 9.2 节）。"""

ConsultId = NewType("ConsultId", str)
"""一场会诊的 id：``"cns_"`` 加 ULID。"""

JobState = Literal["queued", "running", "accepting", "blocked", "accepted", "failed", "cancelled"]


@dataclass(frozen=True)
class JobSpec:
    """派给匠人的一件活。

    ``labels`` 是交代本身的标签（第 2 波 I1 加）：交代用到了什么数据就带什么标签，外来的也照实带；
    工坊把它们与输入文件、上游派工的标签合并，成果取最严的，不让外来内容借派工洗成主人的话。

    ``tools`` 是匠人在沙盒里能经内核代理用的联网工具（第 3 波）；空 = 不联网；必须是该匠人名片
    ``ArtisanInfo.tools`` 的子集，否则 ``ValueError``。
    """

    artisan_id: str
    brief: str
    inputs: tuple[str, ...] = ()
    relay_from: tuple[JobId, ...] = ()
    commission_id: str | None = None
    matter_id: str | None = None
    expected: tuple[str, ...] = ()
    required_sections: tuple[str, ...] = ()
    labels: tuple[Label, ...] = ()
    tools: tuple[WebTool, ...] = ()


@dataclass(frozen=True)
class JobStatus:
    """一次派工现在的样子。"""

    job_id: JobId
    state: JobState
    attempt: int
    artifact_ids: tuple[str, ...]
    blocker: str | None


@dataclass(frozen=True)
class ArtisanInfo:
    """一位匠人的名片。

    ``tools`` 是名片里声明的联网工具（第 3 波，裁定 N4-2、N7-2）；research 段不生效时名册交回的一律是空。
    """

    id: str
    name: str
    specialty: str
    accepts: tuple[str, ...]
    produces: tuple[str, ...]
    version: str
    tools: tuple[WebTool, ...] = ()


@dataclass(frozen=True)
class ConsultSpec:
    """请几位匠人会诊一个问题：各自给结论再比对（契约稿第 9.2 节）。

    Attributes:
        question: 要回答的问题。
        artisan_ids: 2–4 位、不重复、都交得出文字结论的匠人。
        inputs: 输入文件。
        commission_id: 所属委托；同一委托同时至多一场会诊。
        matter_id: 所属事项。
        labels: 交代本身的标签。
        tools: 匠人能用的联网工具。
    """

    question: str
    artisan_ids: tuple[str, ...]
    inputs: tuple[str, ...] = ()
    commission_id: str | None = None
    matter_id: str | None = None
    labels: tuple[Label, ...] = ()
    tools: tuple[WebTool, ...] = ()


@dataclass(frozen=True)
class ConsultStatus:
    """一场会诊现在的样子。

    Attributes:
        consult_id: 会诊 id。
        state: 进行中、有了结论、失败、取消。
        job_ids: 各位匠人的派工。
        conclusion: 比对后的结论，≤ 1000 字。
        agreements: 一致的地方。
        disagreements: 分歧，照实列出。
        artifact_ids: 成果。
    """

    consult_id: ConsultId
    state: Literal["running", "concluded", "failed", "cancelled"]
    job_ids: tuple[JobId, ...]
    conclusion: str | None
    agreements: tuple[str, ...]
    disagreements: tuple[str, ...]
    artifact_ids: tuple[str, ...]


class WorkshopApi(Protocol):
    """工坊的公开入口。"""

    async def dispatch(self, scope: Scope, spec: JobSpec) -> JobId:
        """派一件活。"""
        ...

    async def status(self, scope: Scope, job_id: JobId) -> JobStatus:
        """查一件活的状态。"""
        ...

    async def cancel(self, scope: Scope, job_id: JobId) -> None:
        """取消一件活。"""
        ...

    async def artisans(self, scope: Scope) -> list[ArtisanInfo]:
        """现有的匠人。"""
        ...

    async def consult(self, scope: Scope, spec: ConsultSpec) -> ConsultId:
        """开一场会诊（第 3 波）。

        ``artisan_ids`` 不足 2 位、超过 4 位、有重复、有不认识的、有交不了文字结论的 → ``ValueError``；
        同一委托已有进行中的会诊 → ``ConflictError``。
        """
        ...

    async def consult_status(self, scope: Scope, consult_id: ConsultId) -> ConsultStatus:
        """查一场会诊；没有（或属于别的主人）抛 ``NotFoundError``。"""
        ...
