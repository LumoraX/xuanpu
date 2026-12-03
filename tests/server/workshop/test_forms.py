"""工坊的命令与查询：经总线取消派工、终态被拒、按委托与状态列派工、表单齐备、主人隔离。"""

from __future__ import annotations

import asyncio

import pytest

from server.contexts.workshop.api import JobSpec
from server.contexts.workshop.forms import command_specs, query_specs
from server.kernel.commands import InMemoryCommandBus
from server.kernel.errors import NotFoundError
from tests.fakes.gate import TableGate
from tests.fakes.models import FakeBudget
from tests.server.workshop.support import (
    A,
    B,
    Step,
    Workshop,
    deliver,
    idle,
    make_workshop,
    md,
    serving,
    until,
)


def _bus(ws: Workshop) -> InMemoryCommandBus:
    """工坊的命令与查询登记在一条真总线上（假闸门）。"""
    bus = InMemoryCommandBus(TableGate(FakeBudget()))
    for spec in command_specs(service=lambda: ws.service):
        bus.register(spec)
    for query in query_specs(service=lambda: ws.service):
        bus.register_query(query)
    return bus


def test_cancel_job_form_and_effect() -> None:
    """取消命令：栏 matters、主人地盘、modify、不可撤回、带列表查询，中英表单齐备。"""
    ws = make_workshop()
    bus = _bus(ws)
    (spec,) = command_specs(service=lambda: ws.service)
    assert spec.name == "workshop.cancel_job"
    assert spec.change == "modify" and spec.undoable is False
    assert spec.effect.name == "OWNER_DOMAIN"
    for locale in ("zh", "en"):
        (form,) = bus.forms(locale)
        assert form.command == "workshop.cancel_job"
        assert form.section == "matters" and form.list_query == "workshop.jobs"
        assert [f.name for f in form.fields] == ["job_id"]


async def test_cancel_job_via_bus() -> None:
    """经总线取消在跑的派工：办成、状态 cancelled；再取消一次（终态）ok=False 带原因。"""
    gate = asyncio.Event()
    ws = make_workshop()
    bus = _bus(ws)
    job_id = await ws.service.dispatch(A, JobSpec("document", "写周报", expected=("md",)))
    ws.executor.script(job_id, Step(deliver(("周报.md", "md", md("摘要"))), wait=gate))
    async with serving(ws.runner):
        await until(lambda: _running(ws, job_id))
        done = await bus.dispatch(A, "workshop.cancel_job", {"job_id": job_id})
        assert done.ok, done.reason
        assert done.data == {"job_id": job_id, "state": "cancelled"}
        assert (await ws.job(job_id)).state == "cancelled"
        again = await bus.dispatch(A, "workshop.cancel_job", {"job_id": job_id})
    assert again.ok is False and again.reason and "cancelled" in again.reason
    assert (await ws.event_types()).count("workshop.JobCancelled") == 1


async def _running(ws: Workshop, job_id: str) -> bool:
    """派工已在跑。"""
    return (await ws.job(job_id)).state == "running"  # type: ignore[arg-type]


async def test_cancel_other_owner_not_found() -> None:
    """主人 B 取消 A 的派工：当作不存在，A 的派工不动。"""
    ws = make_workshop()
    bus = _bus(ws)
    job_id = await ws.service.dispatch(A, JobSpec("document", "写周报"))
    with pytest.raises(NotFoundError):
        await bus.dispatch(B, "workshop.cancel_job", {"job_id": job_id})
    assert (await ws.job(job_id)).state == "queued"


async def test_jobs_query_filters_commission() -> None:
    """按委托、按状态列派工，形状齐全；别的主人看不到。"""
    ws = make_workshop()
    ws.executor.default = deliver(("周报.md", "md", md("摘要")))
    bus = _bus(ws)
    first = await ws.service.dispatch(A, JobSpec("document", "一", commission_id="com_1",
                                                 expected=("md",)))
    await idle(ws.runner)
    second = await ws.service.dispatch(A, JobSpec("document", "二", commission_id="com_1"))
    await ws.service.dispatch(A, JobSpec("sheet", "三", commission_id="com_2"))
    out = await bus.query(A, "workshop.jobs", {"commission_id": "com_1"})
    assert [j["job_id"] for j in out["jobs"]] == [first, second]
    row = out["jobs"][0]
    assert set(row) == {"job_id", "artisan_id", "state", "attempt", "artifact_ids", "blocker",
                        "reason_code", "commission_id", "created_at"}
    assert row["state"] == "accepted" and len(row["artifact_ids"]) == 1
    assert row["commission_id"] == "com_1" and isinstance(row["created_at"], str)
    queued = await bus.query(A, "workshop.jobs", {"commission_id": "com_1", "state": "queued"})
    assert [j["job_id"] for j in queued["jobs"]] == [second]
    assert len((await bus.query(A, "workshop.jobs", {}))["jobs"]) == 3
    assert (await bus.query(B, "workshop.jobs", {}))["jobs"] == []
