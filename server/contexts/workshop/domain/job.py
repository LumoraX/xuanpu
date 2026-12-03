"""派工（Job）及其状态机：纯领域，不碰 IO。"""

from __future__ import annotations

from dataclasses import dataclass, replace
from datetime import datetime
from typing import Any

from server.contexts.workshop.api import JobId, JobState, JobStatus
from server.kernel.errors import ConflictError

TERMINAL: frozenset[JobState] = frozenset({"accepted", "failed", "cancelled"})
"""终态，不回退。"""

_NEXT: dict[JobState, frozenset[JobState]] = {
    "queued": frozenset({"running"}),
    "running": frozenset({"accepting", "blocked"}),
    "accepting": frozenset({"running", "accepted", "failed"}),
    "blocked": frozenset(),
}
_ANY_LIVE: frozenset[JobState] = frozenset({"cancelled", "failed"})


@dataclass(frozen=True)
class Job:
    """一次派工的完整状态。"""

    id: JobId
    artisan_id: str
    brief: str
    inputs: tuple[str, ...]
    relay_from: tuple[JobId, ...]
    commission_id: str | None
    matter_id: str | None
    expected: tuple[str, ...]
    required_sections: tuple[str, ...]
    state: JobState
    attempt: int
    rejections: int
    artifacts: tuple[str, ...]
    blocker: str | None
    reason_code: str | None
    feedback: str | None
    created_at: datetime
    updated_at: datetime

    def to_body(self) -> dict[str, Any]:
        """转成可存的字典；时间用带时区的 ISO 字符串。"""
        return {
            "artisan_id": self.artisan_id, "brief": self.brief, "inputs": list(self.inputs),
            "relay_from": list(self.relay_from), "commission_id": self.commission_id,
            "matter_id": self.matter_id, "expected": list(self.expected),
            "required_sections": list(self.required_sections), "state": self.state,
            "attempt": self.attempt, "rejections": self.rejections,
            "artifacts": list(self.artifacts), "blocker": self.blocker,
            "reason_code": self.reason_code, "feedback": self.feedback,
            "created_at": self.created_at.isoformat(), "updated_at": self.updated_at.isoformat(),
        }

    @classmethod
    def from_body(cls, id: JobId, body: dict[str, Any]) -> Job:  # noqa: A002
        """从存的字典还原；缺字段直接抛 KeyError，不静默补默认。"""
        return cls(
            id=id, artisan_id=body["artisan_id"], brief=body["brief"],
            inputs=tuple(body["inputs"]), relay_from=tuple(JobId(j) for j in body["relay_from"]),
            commission_id=body["commission_id"], matter_id=body["matter_id"],
            expected=tuple(body["expected"]), required_sections=tuple(body["required_sections"]),
            state=body["state"], attempt=body["attempt"], rejections=body["rejections"],
            artifacts=tuple(body["artifacts"]), blocker=body["blocker"],
            reason_code=body["reason_code"], feedback=body["feedback"],
            created_at=datetime.fromisoformat(body["created_at"]),
            updated_at=datetime.fromisoformat(body["updated_at"]),
        )

    def status(self) -> JobStatus:
        """对外的状态视图。"""
        return JobStatus(
            job_id=self.id, state=self.state, attempt=self.attempt,
            artifact_ids=self.artifacts, blocker=self.blocker,
        )


def transition(job: Job, to: JobState, *, at: datetime, **changes: Any) -> Job:
    """按状态机迁移；不合法抛 ConflictError。``changes`` 可同时改其他字段。"""
    legal = job.state not in TERMINAL and (to in _NEXT[job.state] or to in _ANY_LIVE)
    if not legal:
        raise ConflictError(f"派工不能从「{job.state}」转到「{to}」")
    return replace(job, state=to, updated_at=at, **changes)


def redo_after_rejection(job: Job, *, feedback: str, at: datetime) -> Job:
    """验收被拒：第一次带说明回去重做，第二次直接失败。"""
    if job.state != "accepting":
        raise ConflictError("只有验收中的派工才能被拒收")
    if job.rejections >= 1:
        return transition(
            job, "failed", at=at, rejections=job.rejections + 1,
            feedback=feedback, reason_code="acceptance_failed",
        )
    return transition(
        job, "running", at=at, rejections=job.rejections + 1,
        attempt=job.attempt + 1, feedback=feedback,
    )


def requeue_after_crash(job: Job, *, at: datetime) -> Job:
    """进程崩溃后把干到一半的活重新排队，次数加一。"""
    if job.state not in {"running", "accepting"}:
        raise ConflictError(f"派工在「{job.state}」不需要重排")
    return replace(job, state="queued", attempt=job.attempt + 1, updated_at=at)
