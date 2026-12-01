"""工坊的事件类型：导入本模块即登记。载荷只放 id、状态码与一句话，不放文件内容。"""

from __future__ import annotations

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
    commission_id: str | None = None


@event_type("workshop.JobBlocked")
class JobBlocked(BaseModel):
    """活卡住了，需要主人或别的条件。"""

    model_config = ConfigDict(extra="forbid")

    job_id: str
    reason_code: str
    needs: str
    commission_id: str | None = None


@event_type("workshop.JobAccepted")
class JobAccepted(BaseModel):
    """交付通过验收。"""

    model_config = ConfigDict(extra="forbid")

    job_id: str
    artifact_ids: list[str]
    checks_passed: list[str]
    commission_id: str | None = None


@event_type("workshop.JobFailed")
class JobFailed(BaseModel):
    """活没干成，附可走的替代办法。"""

    model_config = ConfigDict(extra="forbid")

    job_id: str
    reason_code: str
    alternatives: list[str]
    commission_id: str | None = None


@event_type("workshop.JobCancelled")
class JobCancelled(BaseModel):
    """活被取消。"""

    model_config = ConfigDict(extra="forbid")

    job_id: str
    commission_id: str | None = None
