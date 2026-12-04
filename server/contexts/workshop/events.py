"""工坊的事件类型：导入本模块即登记。载荷只放 id、状态码与一句话，不放文件内容；委托号走事件信封。"""

from __future__ import annotations

from typing import Literal

from pydantic import BaseModel, ConfigDict

from server.kernel.events.registry import event_type


@event_type("workshop.JobStarted")
class JobStarted(BaseModel):
    """匠人开始（或重新开始）干一件活。"""

    model_config = ConfigDict(extra="forbid")

    job_id: str
    artisan_id: str
    relay_from: list[str]
    attempt: int


@event_type("workshop.JobBlocked")
class JobBlocked(BaseModel):
    """活卡住了，需要主人或别的条件。"""

    model_config = ConfigDict(extra="forbid")

    job_id: str
    reason_code: str
    needs: str


@event_type("workshop.JobAccepted")
class JobAccepted(BaseModel):
    """交付通过验收。"""

    model_config = ConfigDict(extra="forbid")

    job_id: str
    artifact_ids: list[str]
    checks_passed: list[str]


@event_type("workshop.JobFailed")
class JobFailed(BaseModel):
    """活没干成，附可走的替代办法。"""

    model_config = ConfigDict(extra="forbid")

    job_id: str
    reason_code: str
    alternatives: list[str]


@event_type("workshop.JobCancelled")
class JobCancelled(BaseModel):
    """活被取消。"""

    model_config = ConfigDict(extra="forbid")

    job_id: str


# 第 3 波（契约稿第 10.2 节；发出者 N7）。


@event_type("workshop.ConsultStarted")
class ConsultStarted(BaseModel):
    """请几位匠人会诊。"""

    model_config = ConfigDict(extra="forbid")

    consult_id: str
    artisan_ids: list[str]
    job_ids: list[str]


@event_type("workshop.ConsultConcluded")
class ConsultConcluded(BaseModel):
    """会诊有了结论（或失败）：只记一致与分歧的条数，不记内容。"""

    model_config = ConfigDict(extra="forbid")

    consult_id: str
    state: Literal["concluded", "failed"]
    agreements: int
    disagreements: int
    artifact_ids: list[str]
