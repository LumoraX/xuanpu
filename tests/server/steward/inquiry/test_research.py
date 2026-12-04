"""调研匠人那一路（设计稿第 5.3 节；契约稿第 9.2 节）：失败、成果版本不认识、没派成。"""

from __future__ import annotations

import json
from typing import TYPE_CHECKING, Any

from server.contexts.steward.inquiry.extension import RESEARCH
from tests.fakes.workshop import FakeWorkshop
from tests.server.steward.harness import model_reply, tool_call
from tests.server.steward.inquiry.turns import turn_world
from tests.server.steward.turn_rig import A, answer, emit, turn, understand

if TYPE_CHECKING:
    from tests.server.steward.inquiry.turns import Bits

ASK = "帮我查查盛岳资本的背景，周三前给我"


async def dispatched(b: Bits) -> str:
    """主人交代、管家派调研，交回派工号。"""
    await turn(b.r, ASK, [
        model_reply(understand(is_commission=True)),
        model_reply(tool_call(RESEARCH, question="盛岳资本背景", subject="盛岳资本",
                              brief="查盛岳资本的工商与融资")),
        answer("派人去查了。")])
    page = await b.r.w.storage.documents.query(A, "steward.inquiry")  # type: ignore[attr-defined]
    return str(page.items[0].body["job_id"])


async def state(b: Bits) -> str:
    """唯一一件查证的状态。"""
    return str((await b.inquiries())[0]["state"])


async def test_job_failed_marks_failed() -> None:
    """JobFailed → failed。"""
    b = turn_world()
    job = await dispatched(b)
    assert await state(b) == "running"
    await emit(b.r, A, "workshop.JobFailed", {"job_id": job, "reason_code": "x",
                                              "alternatives": []})
    assert await state(b) == "failed"


async def test_unknown_version_records_one_report() -> None:
    """findings.json 版本不认识：只记一条「调研报告」待核实，出处指向报告成果。"""
    b = turn_world()
    job = await dispatched(b)
    report = await b.artifacts.put(b.r, "盛岳资本.md", b"# report")
    bad = await b.artifacts.put(b.r, "findings.json", json.dumps({"version": 2}).encode())
    await emit(b.r, A, "workshop.JobAccepted", {"job_id": job, "artifact_ids": [report, bad],
                                                "checks_passed": []})
    assert await state(b) == "resolved"
    assert len(b.memory.records) == 1
    payload: dict[str, Any] = b.memory.records[0][0]
    assert payload["value"] == "调研报告：盛岳资本.md" and payload["source_ref"] == report
    assert payload["provenance"] == "pending"


async def test_dispatch_refused_fails_quietly_with_message() -> None:
    """名册里没有带联网工具的调研匠人（N7 之前）：查证记失败，告诉规划先用 inquiry_check。"""
    b = turn_world()
    b.r.w.workshop = FakeWorkshop(b.r.w.storage)  # type: ignore[assignment]
    await turn(b.r, ASK, [
        model_reply(understand(is_commission=True)),
        model_reply(tool_call(RESEARCH, question="盛岳资本背景", brief="查盛岳资本")),
        answer("先查一面。")])
    assert await state(b) == "failed"
    assert "inquiry_check" in json.dumps([c.request.messages for c in b.r.w.model.calls],
                                         ensure_ascii=False, default=str)


async def test_job_accepted_redelivered_records_once() -> None:
    """同一个 JobAccepted 投两次：记忆只写一遍（全分支评审 5）。"""
    b = turn_world()
    job = await dispatched(b)
    doc = {"version": 1, "question": "q", "not_found": [], "findings": [
        {"statement": "注册资本一亿", "value_key": "1亿", "url": "https://a.com/1",
         "host": "a.com", "title": "t", "fetched_at": "2026-12-04T10:00:00+08:00",
         "trust": "external"}]}
    aid = await b.artifacts.put(b.r, "findings.json", json.dumps(doc).encode())
    for _ in range(2):
        await emit(b.r, A, "workshop.JobAccepted", {"job_id": job, "artifact_ids": [aid],
                                                    "checks_passed": []})
    assert await state(b) == "resolved" and len(b.memory.records) == 1
