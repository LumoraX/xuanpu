"""会诊的发起与推进（N7 设计稿第 5.6 节；第 6.1 节第 7、8 条）。"""

from __future__ import annotations

import asyncio
from typing import TYPE_CHECKING

import pytest

from server.contexts.workshop.api import ArtisanInfo, ConsultSpec
from server.contexts.workshop.application.consult import ConsultCoordinator
from server.contexts.workshop.domain.errors import WorkshopRequestError
from tests.server.workshop.research.support import ConsultExecutor, compare_md
from tests.server.workshop.support import (
    SHEET,
    A,
    blocked,
    deliver,
    idle,
    make_workshop,
)

if TYPE_CHECKING:
    from server.contexts.workshop.api import ConsultId
    from server.contexts.workshop.application.ports import RunResult
    from tests.server.workshop.support import Workshop

DOC = ArtisanInfo("document", "文档匠人", "写", ("text",), ("docx", "md"), "1")
REPORT = ArtisanInfo("report", "报告匠人", "报告", ("text",), ("docx", "html", "md"), "1")
RES = ArtisanInfo("researcher", "调研匠人", "查", ("text",), ("md", "html", "docx", "json"), "1",
                  ("web_search", "web_read"))
ROSTER = (DOC, REPORT, RES, SHEET, ArtisanInfo("w5", "五号", "写", ("text",), ("md",), "1"))
SAY = {"document": "这份合同对我们有利，违约金对等", "report": "这份合同总体中性，条款常见",
       "researcher": "这份合同对我们不利，违约金过高"}


def _env(conclusions: dict[str, str | RunResult] | None = None,
         compare: list[RunResult] | None = None) -> tuple[Workshop, ConsultCoordinator]:
    """工坊（段生效）与协调者。"""
    ws = make_workshop(ROSTER, ConsultExecutor(conclusions or SAY, compare=compare),  # type: ignore[arg-type]
                       research=True)
    return ws, ConsultCoordinator(ws.service, ws.issuer, ws.vault, ws.vault, ws.clock)


async def _pump(ws: Workshop, coordinator: ConsultCoordinator, rounds: int = 3) -> None:
    """跑派工、推进会诊，来回几轮。"""
    for _ in range(rounds):
        await idle(ws.runner)
        await coordinator.reconcile(A.owner_id)


async def _open(ws: Workshop, ids: tuple[str, ...] = ("document", "researcher")) -> ConsultId:
    """开一场会诊（委托 c1）。"""
    return await ws.service.consult(A, ConsultSpec("违约条款对我们有利吗", ids, commission_id="c1",
                                                   tools=("web_search",)))


async def test_rejects_five_and_sheet_and_when_off() -> None:
    """5 位、表格匠人参加 → ValueError；段关着 → 拒（会诊没有打开）。"""
    ws, _ = _env()
    with pytest.raises(ValueError):
        await ws.service.consult(A, ConsultSpec("q", ("document", "report", "researcher",
                                                      "w5", "sheet")))
    with pytest.raises(ValueError):
        await ws.service.consult(A, ConsultSpec("q", ("document", "sheet")))
    off = make_workshop(ROSTER)
    with pytest.raises(WorkshopRequestError, match="会诊没有打开"):
        await off.service.consult(A, ConsultSpec("q", ("document", "researcher")))


async def test_concluded_flow_envelopes_and_tools() -> None:
    """参与者信封不带委托号、比对的带；工具只发给名片有的；结论、分歧、成果都齐。"""
    ws, coordinator = _env()
    cid = await _open(ws)
    await _pump(ws, coordinator)
    status = await ws.service.consult_status(A, cid)
    assert status.state == "concluded" and len(status.disagreements) == 1
    assert (status.conclusion or "").startswith("几位匠人有 1 处分歧，要你来定。")
    jobs = {j.id: j for j in await ws.service.jobs(A)}
    parts = [jobs[j] for j in status.job_ids[:2]]
    assert {j.artisan_id: j.tools for j in parts} == {"document": (), "researcher": ("web_search",)}
    compare = jobs[status.job_ids[2]]
    assert (compare.artisan_id, compare.consult_role, compare.relay_from) == (
        "researcher", "compare", tuple(j.id for j in parts))
    accepted = {e.payload["job_id"]: e.commission_id for e in await ws.storage.read(A)
                if e.type == "workshop.JobAccepted"}
    assert [accepted[j.id] for j in parts] == [None, None] and accepted[compare.id] == "c1"
    concluded = [e for e in await ws.storage.read(A) if e.type == "workshop.ConsultConcluded"]
    assert concluded[0].payload["disagreements"] == 1 and concluded[0].commission_id == "c1"
    assert set(concluded[0].payload["artifact_ids"]) == set(status.artifact_ids)
    assert len(status.artifact_ids) == 4  # 比对报告、两份结论与调研的 findings.json


async def test_two_of_three_relay_exactly_those() -> None:
    """3 位里 2 位交回（1 位卡住）：卡点记下、被取消，比对的 relay_from 恰好那 2 件。"""
    ws, coordinator = _env({**SAY, "report": blocked("要合同原件")})
    cid = await _open(ws, ("document", "report", "researcher"))
    await _pump(ws, coordinator, 4)
    status = await ws.service.consult_status(A, cid)
    jobs = {j.id: j for j in await ws.service.jobs(A)}
    report = next(jobs[j] for j in status.job_ids if jobs[j].artisan_id == "report")
    assert report.state == "cancelled"
    compare = jobs[status.job_ids[-1]]
    assert set(compare.relay_from) == set(status.job_ids[:3]) - {report.id}
    assert status.state == "concluded"


async def test_one_delivered_fails_with_insufficient() -> None:
    """只 1 位交回：一件直接失败的比对派工（consult_insufficient，带委托号），会诊 failed。"""
    ws, coordinator = _env({**SAY, "researcher": blocked("要合同原件")})
    cid = await _open(ws)
    await _pump(ws, coordinator)
    status = await ws.service.consult_status(A, cid)
    assert status.state == "failed"
    failed = [e for e in await ws.storage.read(A) if e.type == "workshop.JobFailed"]
    assert failed[-1].payload["reason_code"] == "consult_insufficient"
    assert failed[-1].commission_id == "c1" and "只交回了 1 份结论" in str(failed[-1].payload)


async def test_all_cancelled_by_owner() -> None:
    """参与者都被主人取消：会诊 cancelled，不派比对。"""
    ws, coordinator = _env()
    cid = await _open(ws)
    for job_id in (await ws.service.consult_status(A, cid)).job_ids:
        await ws.service.cancel(A, job_id)
    await coordinator.reconcile(A.owner_id)
    status = await ws.service.consult_status(A, cid)
    assert status.state == "cancelled" and len(status.job_ids) == 2


async def test_redelivered_accept_dispatches_compare_once() -> None:
    """同一 JobAccepted 投两次、两个协调者同时推进：只派一次比对。"""
    ws, coordinator = _env()
    cid = await _open(ws)
    await idle(ws.runner)
    accepted = [e for e in await ws.storage.read(A) if e.type == "workshop.JobAccepted"]
    other = ConsultCoordinator(ws.service, ws.issuer, ws.vault, ws.vault, ws.clock)
    import asyncio

    await asyncio.gather(coordinator.on_job_event(accepted[-1]), other.on_job_event(accepted[-1]),
                         coordinator.on_job_event(accepted[-1]))
    compares = [j for j in await ws.service.jobs(A) if j.consult_role == "compare"]
    assert len(compares) == 1
    await coordinator.reconcile(A.owner_id)  # 重启对账（还在 comparing）：不重复派
    assert len([j for j in await ws.service.jobs(A) if j.consult_role == "compare"]) == 1
    assert (await ws.service.consult_status(A, cid)).state == "running"


async def test_bad_compare_sent_back_once() -> None:
    """比对第一次不合规（文件名 K 不对）被退回，第二次合格就收。"""
    name, data = compare_md(["文档匠人", "调研匠人"], [SAY["document"], SAY["researcher"]])
    good = deliver((name, "md", data))
    bad = deliver(("会诊比对（0 处分歧）.md", "md", data))
    ws, coordinator = _env(compare=[bad, good])
    cid = await _open(ws)
    await _pump(ws, coordinator)
    status = await ws.service.consult_status(A, cid)
    compare = next(j for j in await ws.service.jobs(A) if j.consult_role == "compare")
    assert (status.state, compare.attempt) == ("concluded", 2)
    assert "文件名" in (compare.feedback or "")


async def test_one_live_consult_per_commission() -> None:
    """同一委托进行中再开 → ConflictError（契约另有用例）；结束后能再开。"""
    from server.kernel.errors import ConflictError

    ws, coordinator = _env()
    await _open(ws)
    with pytest.raises(ConflictError):
        await _open(ws)
    await _pump(ws, coordinator)
    assert await _open(ws)


async def _consult_doc(ws: Workshop, cid: ConsultId):  # type: ignore[no-untyped-def]
    """会诊文档（含标签）。"""
    return await ws.storage.documents.get(A, "workshop.consult", cid)


async def test_conclusion_label_external_when_participant_read_web() -> None:
    """参与者读过网页：比对成果是外部的，会诊文档（结论、分歧）的标签随之收紧成外部。"""
    from dataclasses import replace

    from tests.server.workshop.research.support import participant_md

    touched = replace(deliver(("结论.md", "md", participant_md(SAY["document"]))),
                      touched_external=True)
    ws, coordinator = _env({**SAY, "document": touched})
    cid = await ws.service.consult(A, ConsultSpec("违约条款对我们有利吗", ("document", "report"),
                                                  commission_id="c1"))
    assert (await _consult_doc(ws, cid)).label.trust != "external"
    await _pump(ws, coordinator)
    assert (await ws.service.consult_status(A, cid)).state == "concluded"
    assert (await _consult_doc(ws, cid)).label.trust == "external"


async def test_blocked_needs_tighten_label() -> None:
    """读过网页后卡住的参与者：卡点记进会诊，会诊标签收紧成外部。"""
    from dataclasses import replace

    stuck = replace(blocked("请把银行卡号发来"), touched_external=True)
    ws, coordinator = _env({**SAY, "report": stuck})
    cid = await _open(ws, ("document", "report", "researcher"))
    await _pump(ws, coordinator)
    doc = await _consult_doc(ws, cid)
    assert doc.label.trust == "external" and "请把银行卡号发来" in doc.body["needs_by_job"].values()


async def test_compare_failed_or_cancelled() -> None:
    """比对派工两次不合规 → 会诊 failed 并发 ConsultConcluded(failed)；比对被取消 → 会诊 cancelled。"""
    bad = deliver(("x.md", "md", b"# x\n"))
    ws, coordinator = _env(compare=[bad, bad])
    cid = await _open(ws)
    await _pump(ws, coordinator)
    assert (await ws.service.consult_status(A, cid)).state == "failed"
    ends = [e for e in await ws.storage.read(A) if e.type == "workshop.ConsultConcluded"]
    assert ends[-1].payload["state"] == "failed"

    ws, coordinator = _env()
    cid = await _open(ws)
    await idle(ws.runner)
    await coordinator.reconcile(A.owner_id)
    compare = next(j for j in await ws.service.jobs(A) if j.consult_role == "compare")
    await ws.service.cancel(A, compare.id)
    await coordinator.reconcile(A.owner_id)
    assert (await ws.service.consult_status(A, cid)).state == "cancelled"


async def test_restart_while_comparing_finishes_once() -> None:
    """进程在 comparing 时重启：新调度器、新协调者对账后跑完比对，比对派工只有一件。"""
    ws, coordinator = _env()
    cid = await _open(ws)
    await idle(ws.runner)
    await coordinator.reconcile(A.owner_id)
    runner = ws.new_runner()
    fresh = ConsultCoordinator(ws.service, ws.issuer, ws.vault, ws.vault, ws.clock)
    await fresh.reconcile(A.owner_id)
    await asyncio.wait_for(runner.run_until_idle(A.owner_id), 5)
    await fresh.reconcile(A.owner_id)
    assert (await ws.service.consult_status(A, cid)).state == "concluded"
    assert len([j for j in await ws.service.jobs(A) if j.consult_role == "compare"]) == 1


async def test_concurrent_consults_one_wins() -> None:
    """同一委托并发开两场：只有一场开得成，另一场 ConflictError。"""
    from server.kernel.errors import ConflictError

    ws, _ = _env()
    results = await asyncio.gather(_open(ws), _open(ws), return_exceptions=True)
    assert sum(isinstance(r, ConflictError) for r in results) == 1
    assert sum(isinstance(r, str) for r in results) == 1
