"""工坊应用层的端口：执行器（真正让匠人干活的那一层）与匠人名册。"""

from __future__ import annotations

from dataclasses import dataclass
from typing import TYPE_CHECKING, Protocol

if TYPE_CHECKING:
    from collections.abc import Mapping

    from server.contexts.workshop.api import ArtisanInfo, JobId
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


@dataclass(frozen=True)
class RunResult:
    """匠人一次干活的结果：交付清单与文件，或说明卡在哪里。"""

    manifest: bytes | None
    files: Mapping[str, bytes]
    needs: str | None
    """非空表示卡住了，要主人补什么（一句话）。"""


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
