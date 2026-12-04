"""调研匠人端到端（N7 设计稿第 6.2 节）：真工坊、真 taifeng 引擎与匠人包、passthrough 沙盒、脚本化模型、
假搜索与假网页（都过同一个闸门）。

主人「查一下宁拓储能去年的营收」→ 派 ``researcher``（两件联网工具）→ 搜 2 次、读 3 页 → 交 ``report.md`` 与
``findings.json``（2 条，同一 ``value_key``、两个域名）→ 验收通过 → 成果标签外部、``JobAccepted`` 带委托号；
判定 5 条 ``SEARCH``、0 条 ``OUTWARD``。
"""

from __future__ import annotations

import asyncio
import json
import sys
from typing import TYPE_CHECKING

from server.composition.workshop import ARTISANS_DIR
from server.contexts.vault.application.service import VaultService
from server.contexts.workshop.adapters.roster import PackageRoster
from server.contexts.workshop.adapters.sandbox_runner import SandboxJobExecutor
from server.contexts.workshop.api import JobSpec
from server.contexts.workshop.application.runner import JobRunner
from server.contexts.workshop.application.service import WorkshopService
from server.kernel.gate.ports import EffectClass
from server.kernel.storage.memory import MemoryStorage
from tests.fakes.gate import TableGate
from tests.fakes.models import FakeBudget, ScriptedModel, reply
from tests.fakes.scope import FakeScopeIssuer
from tests.server.workshop.passthrough import PassthroughSandboxProvider
from tests.server.workshop.research.support import (
    T1,
    LinkedReader,
    Net,
    ScriptedSearch,
    finding,
    obs,
)
from tests.server.workshop.support import A, TickClock
from tests.server.workshop.test_sandbox_runner import call, manifest, write

if TYPE_CHECKING:
    from pathlib import Path

IR = "https://ir.ningtuo.example/2025"
NEWS = "https://news.example/ningtuo-2025"
EXTRA = "https://ningtuo.example/about"
REPORT = ("# 结论\n宁拓储能 2025 年营收约 12.3 亿元。\n# 发现\n- 年报披露营收 12.3 亿元 [1]\n"
          "- 媒体报道营收 12.3 亿元 [2]\n# 出处\n[1] " + IR + "\n[2] " + NEWS + "\n")


async def test_research_end_to_end(tmp_path: Path) -> None:
    """搜 2 次、读 3 页、交报告与 findings.json，验收通过，成果外部，判定 5 条 SEARCH。"""
    gate = TableGate(FakeBudget("normal"))
    search = ScriptedSearch({"宁拓储能 营收": [obs(IR, "年报"), obs(NEWS, "新闻")],
                             "宁拓储能 简介": [obs(EXTRA, "简介")]}, gate=gate)
    reader = LinkedReader({u: obs(u, "营收 12.3 亿元") for u in (IR, NEWS, EXTRA)}, gate=gate)
    net = Net(search, reader)
    items = [finding(IR, value_key="营收=12.3亿"), finding(NEWS, value_key="营收=12.3亿")]
    findings = {"version": 1, "question": "宁拓储能去年的营收", "findings": items,
                "not_found": []}
    model = ScriptedModel([
        call("web_search", query="宁拓储能 营收"), call("web_search", query="宁拓储能 简介"),
        call("web_read", url=IR), call("web_read", url=NEWS), call("web_read", url=EXTRA),
        write("outputs/report.md", REPORT), write("outputs/findings.json", findings),
        write("outputs/manifest.json", manifest(("outputs/report.md", "调研报告.md", "md"),
                                                ("outputs/findings.json", "findings.json",
                                                 "json"))),
        reply("交了调研报告与 findings.json。")])
    clock = TickClock()
    storage = MemoryStorage(clock=clock)
    vault = VaultService(storage, clock=clock)
    roster = PackageRoster(ARTISANS_DIR, research=True)
    executor = SandboxJobExecutor(
        PassthroughSandboxProvider(), roster, model, workspace_root=tmp_path / "work",
        python=sys.executable, extra_readable_roots=(), max_output_bytes=5_000_000,
        web_tools=net.factory())
    runner = JobRunner(storage, FakeScopeIssuer(), vault, vault, executor, clock, max_parallel=1,
                       max_seconds=60, max_bytes=5_000_000, roster=roster)
    service = WorkshopService(storage, vault, vault, roster, runner, clock, research=True)
    job = await service.dispatch(A, JobSpec("researcher", "查一下宁拓储能去年的营收",
                                            commission_id="c1", tools=("web_search", "web_read")))
    await asyncio.wait_for(runner.run_until_idle(A.owner_id), 60)

    status = await service.status(A, job)
    assert status.state == "accepted", (await service.jobs(A))[0].feedback
    infos = [await vault.artifact(A, a) for a in status.artifact_ids]
    assert sorted(i.name for i in infos) == ["findings.json", "调研报告.md"]
    for info in infos:
        assert (await vault.info(A, info.file_id)).label.trust == "external"
    stored = json.loads((await vault.get(A, next(i for i in infos
                                                  if i.name == "findings.json").file_id)).data)
    assert {f["host"] for f in stored["findings"]} == {"ir.ningtuo.example", "news.example"}
    assert stored["findings"][0]["fetched_at"] == T1.isoformat()
    effects = [r.request.effect for r in gate.decisions.values()]
    assert effects.count(EffectClass.SEARCH) == 5 and EffectClass.OUTWARD not in effects
    assert search.queries == ["宁拓储能 营收", "宁拓储能 简介"] and len(reader.reads) == 3
    accepted = [e for e in await storage.read(A) if e.type == "workshop.JobAccepted"]
    assert accepted[0].commission_id == "c1"
    names = {t["name"] if "name" in t else t["function"]["name"]
             for t in model.calls[0].request.tools}
    assert {"web_search", "web_read", "shell_exec"} <= names
