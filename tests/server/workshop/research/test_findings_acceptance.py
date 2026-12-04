"""调研交付的代码验收（N7 设计稿第 5.2 节；第 6.1 节第 6 条）。"""

from __future__ import annotations

import json
from datetime import timedelta
from typing import TYPE_CHECKING, Any

import pytest

from server.contexts.workshop.api import ArtisanInfo, JobSpec
from tests.server.workshop.research.support import (
    T1,
    LinkedReader,
    Net,
    ScriptedSearch,
    ToolDrivenExecutor,
    call,
    finding,
    obs,
    research_delivery,
)
from tests.server.workshop.support import (
    ARTISANS,
    A,
    ScriptedExecutor,
    deliver,
    idle,
    make_workshop,
    md,
)

if TYPE_CHECKING:
    from server.contexts.workshop.adapters.web_tools import ArtisanWebTools
    from server.contexts.workshop.application.ports import RunRequest, RunResult

PAGE = "https://ningtuo.example/ir"
RESEARCHER = ArtisanInfo("researcher", "调研", "查", ("text",), ("md", "html", "docx", "json"),
                         "1", ("web_search", "web_read"))


async def _run(first: RunResult, second: RunResult | None = None):  # type: ignore[no-untyped-def]
    """搜一次（P 进账本、时间 T1），第一次交 ``first``、第二次交 ``second``（缺省合格的）。"""
    net = Net(ScriptedSearch({"宁拓": [obs(PAGE, "宁拓")]}), LinkedReader({}))
    results = [first, second or research_delivery([finding(PAGE)], cited=[PAGE])]

    async def script(tools: ArtisanWebTools, req: RunRequest) -> RunResult:
        await call(tools, "web_search", query="宁拓")
        return results.pop(0)

    executor = ToolDrivenExecutor(net.factory(), script)
    ws = make_workshop((*ARTISANS, RESEARCHER), executor, research=True)  # type: ignore[arg-type]
    job = await ws.service.dispatch(A, JobSpec("researcher", "查宁拓营收", tools=("web_search",)))
    await idle(ws.runner)
    return ws, job


def _many(n: int) -> list[dict[str, Any]]:
    """n 条合格的发现。"""
    return [finding(PAGE) for _ in range(n)]


@pytest.mark.parametrize(("bad", "phrase"), [
    (research_delivery([finding("https://evil.example/x")]), "不是这次搜到或读过的"),
    (research_delivery([finding(PAGE, host="other.example")]), "host"),
    (research_delivery([finding(PAGE, at=T1 + timedelta(seconds=2))]), "fetched_at"),
    (research_delivery([finding(PAGE, trust="owner")]), "字段不合格"),
    (research_delivery(_many(51)), "字段不合格"),
    (research_delivery([finding(PAGE)], cited=["https://evil.example/y"]), "出处"),
    (deliver(("报告.md", "md", md("结论", "发现", "出处"))), "findings.json"),
    (deliver(("报告.md", "md", md("结论"))), "缺少章节「发现」"),
])
async def test_bad_research_delivery_is_sent_back(bad: RunResult, phrase: str) -> None:
    """不合格就退回重做一次（意见里点明问题）；第二次合格就收。"""
    ws, job = await _run(bad)
    status = await ws.service.status(A, job)
    assert (status.state, status.attempt) == ("accepted", 2)
    assert phrase in (await ws.job(job)).feedback  # type: ignore[operator]


async def test_good_delivery_stores_json_artifact_external() -> None:
    """合格的：findings.json 存成 application/json 成果、与报告同列、标签都是外部。"""
    ws, job = await _run(research_delivery([finding(PAGE)], cited=[PAGE]))
    status = await ws.service.status(A, job)
    assert (status.state, status.attempt) == ("accepted", 1)
    infos = [await ws.vault.artifact(A, a) for a in status.artifact_ids]
    assert sorted(i.name for i in infos) == ["findings.json", "报告.md"]
    data = next(i for i in infos if i.name == "findings.json")
    assert data.content_type == "application/json"
    for info in infos:
        assert (await ws.vault.info(A, info.file_id)).label.trust == "external"
    content = await ws.vault.get(A, data.file_id)
    assert json.loads(content.data)["findings"][0]["url"] == PAGE


async def test_document_artisan_cannot_deliver_json() -> None:
    """名片不交 json 的匠人清单里写 json：两次都被拒 → acceptance_failed。"""
    bad = deliver(("周报.md", "md", md("x")), ("data.json", "json", b"{}"))
    ws = make_workshop(executor=ScriptedExecutor(bad))
    job = await ws.service.dispatch(A, JobSpec("document", "写周报"))
    await idle(ws.runner)
    found = await ws.job(job)
    assert (found.state, found.reason_code) == ("failed", "acceptance_failed")
    assert "不交 json" in (found.feedback or "")


async def test_findings_without_tools_cannot_claim_findings() -> None:
    """不带联网工具派给调研匠人：交空的 findings.json 照收；编了发现的被退回（账本是空的）。"""
    made_up = research_delivery([finding(PAGE)], cited=[])
    empty = research_delivery([])
    ws = make_workshop((*ARTISANS, RESEARCHER), ScriptedExecutor(), research=True)
    ws.executor.then(made_up, empty)
    job = await ws.service.dispatch(A, JobSpec("researcher", "按材料写结论", expected=("md",)))
    await idle(ws.runner)
    found = await ws.job(job)
    assert (found.state, found.attempt) == ("accepted", 2)
    assert "不是这次搜到或读过的" in (found.feedback or "")
