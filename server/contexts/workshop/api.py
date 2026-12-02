"""工坊上下文（匠人派工）的公开协议与值类型（规范第 7.7 节）。"""

from __future__ import annotations

from dataclasses import dataclass
from typing import TYPE_CHECKING, Literal, NewType, Protocol

if TYPE_CHECKING:
    from server.kernel.scope import Label, Scope

JobId = NewType("JobId", str)
"""一次派工的 id。"""

JobState = Literal["queued", "running", "accepting", "blocked", "accepted", "failed", "cancelled"]


@dataclass(frozen=True)
class JobSpec:
    """派给匠人的一件活。

    ``labels`` 是交代本身的标签（第 2 波 I1 加）：交代用到了什么数据就带什么标签，外来的也照实带；
    工坊把它们与输入文件、上游派工的标签合并，成果取最严的，不让外来内容借派工洗成主人的话。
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
    """一位匠人的名片。"""

    id: str
    name: str
    specialty: str
    accepts: tuple[str, ...]
    produces: tuple[str, ...]
    version: str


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
