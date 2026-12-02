"""派工状态机、交付清单与工坊事件的测试。"""

from __future__ import annotations

from dataclasses import replace
from datetime import UTC, datetime
from typing import get_args

import pytest
from pydantic import ValidationError

from server.contexts.workshop import events
from server.contexts.workshop.api import JobId, JobState
from server.contexts.workshop.domain.job import (
    TERMINAL,
    Job,
    redo_after_rejection,
    requeue_after_crash,
    transition,
)
from server.kernel.errors import ConflictError

T0 = datetime(2026, 12, 1, 8, 0, tzinfo=UTC)
T1 = datetime(2026, 12, 1, 9, 0, tzinfo=UTC)


def make_job(state: JobState = "queued", **kw: object) -> Job:
    """造一个派工。"""
    base = Job(
        id=JobId("j1"), artisan_id="document", brief="写周报", inputs=("f1",), relay_from=(JobId("j0"),),
        commission_id="c1", matter_id=None, expected=("docx",), required_sections=("摘要",),
        state=state, attempt=1, rejections=0, artifacts=(), blocker=None, reason_code=None,
        feedback=None, created_at=T0, updated_at=T0,
    )
    return replace(base, **kw)  # type: ignore[arg-type]


LEGAL = [
    ("queued", "running"), ("running", "accepting"), ("running", "blocked"),
    ("accepting", "running"), ("accepting", "accepted"), ("accepting", "failed"),
    ("queued", "cancelled"), ("running", "failed"), ("blocked", "cancelled"), ("blocked", "failed"),
    ("accepting", "cancelled"),
]


def test_legal_transitions_and_terminal_never_moves() -> None:
    """合法迁移成功；终态不动。"""
    for src, dst in LEGAL:
        moved = transition(make_job(src), dst, at=T1)  # type: ignore[arg-type]
        assert moved.state == dst and moved.updated_at == T1
    assert transition(make_job("queued"), "running", at=T1).attempt == 1
    for term in TERMINAL:
        for dst in get_args(JobState):
            with pytest.raises(ConflictError):
                transition(make_job(term), dst, at=T1)
    with pytest.raises(ConflictError):
        transition(make_job("queued"), "accepted", at=T1)
    done = transition(make_job("accepting"), "accepted", at=T1, artifacts=("a1",))
    assert done.artifacts == ("a1",)


def test_second_rejection_fails() -> None:
    """第一次拒收重做，第二次直接失败。"""
    first = redo_after_rejection(make_job("accepting"), feedback="缺少成果：docx", at=T1)
    assert (first.state, first.attempt, first.rejections, first.feedback) == ("running", 2, 1, "缺少成果：docx")
    second = redo_after_rejection(replace(first, state="accepting"), feedback="还缺", at=T1)
    assert second.state == "failed" and second.reason_code == "acceptance_failed"


def test_requeue_increments_attempt() -> None:
    """崩溃后重排，attempt 加一。"""
    for st in ("running", "accepting"):
        job = requeue_after_crash(make_job(st), at=T1)  # type: ignore[arg-type]
        assert job.state == "queued" and job.attempt == 2
    with pytest.raises(ConflictError):
        requeue_after_crash(make_job("blocked"), at=T1)


def test_body_roundtrip() -> None:
    """to_body / from_body 精确往返。"""
    job = make_job("blocked", blocker="缺文件", artifacts=("a",), feedback="x")
    body = job.to_body()
    assert isinstance(body["created_at"], str)
    assert Job.from_body(job.id, body) == job
    st = job.status()
    assert (st.job_id, st.state, st.attempt, st.artifact_ids, st.blocker) == ("j1", "blocked", 1, ("a",), "缺文件")


def test_event_payloads_forbid_extra() -> None:
    """事件载荷不收多余字段。"""
    ok = events.JobStarted(job_id="j", artisan_id="document", relay_from=[], attempt=1)
    assert "commission_id" not in ok.model_dump()
    for cls, kw in [
        (events.JobStarted, {"job_id": "j", "artisan_id": "a", "relay_from": [], "attempt": 1}),
        (events.JobBlocked, {"job_id": "j", "reason_code": "r", "needs": "n"}),
        (events.JobAccepted, {"job_id": "j", "artifact_ids": [], "checks_passed": []}),
        (events.JobFailed, {"job_id": "j", "reason_code": "r", "alternatives": []}),
        (events.JobCancelled, {"job_id": "j"}),
    ]:
        cls(**kw)
        with pytest.raises(ValidationError):
            cls(**kw, extra_field=1)
