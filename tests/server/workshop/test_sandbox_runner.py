"""沙盒执行器：真的起 taifeng 引擎、真的跑复制来的技能脚本，模型用脚本回放。

沙盒用仅测试的 ``PassthroughSandboxProvider``（本机测试环境套不上真沙盒），隔离本身由
``test_sandbox_isolation.py`` 在能开沙盒的环境里验证。
"""

from __future__ import annotations

import asyncio
import io
import json
import os
import shlex
import stat
import subprocess
import sys
from decimal import Decimal
from pathlib import Path
from typing import TYPE_CHECKING, Any

import pytest
from taifeng_sandbox import SandboxPolicyError

from server.contexts.workshop.adapters.roster import PackageRoster
from server.contexts.workshop.adapters.sandbox_runner import SandboxJobExecutor
from server.contexts.workshop.api import JobId
from server.contexts.workshop.application.acceptance import check, parse_manifest
from server.contexts.workshop.application.ports import JobInput, RunRequest
from server.kernel.models.ports import ModelResponse, Usage, UsagePurpose
from server.kernel.scope import OWNER_LABEL, Actor
from tests.fakes.models import ScriptedModel, reply
from tests.fakes.scope import scope_for
from tests.server.workshop.passthrough import PassthroughSandboxProvider

if TYPE_CHECKING:
    from server.contexts.workshop.application.ports import RunResult

REPO = Path(__file__).resolve().parents[3]
ARTISANS = REPO / "plugins" / "artisans"
PNG = b"\x89PNG\r\n\x1a\n"


def call(name: str, **arguments: Any) -> ModelResponse:
    """模型要调一个工具。"""
    calls = [{"call_id": f"c_{name}_{abs(hash(json.dumps(arguments, sort_keys=True))) % 10**8}",
              "name": name, "arguments": json.dumps(arguments, ensure_ascii=False)}]
    return ModelResponse(text="", tool_calls=calls, citations=[], usage=Usage(1, 1, Decimal(0)))


def write(path: str, content: Any) -> ModelResponse:
    """模型用沙盒里的 shell 命令写工作区里的文件（字典写成 JSON）；引擎没有进程内文件工具。"""
    text = content if isinstance(content, str) else json.dumps(content, ensure_ascii=False)
    quoted = shlex.quote(path)
    return call("shell_exec", command=f"mkdir -p \"$(dirname {quoted})\" && "
                                      f"printf %s {shlex.quote(text)} > {quoted}")


def skill_script(skill: str, script: str, *args: str) -> list[ModelResponse]:
    """进子技能跑一个脚本：入口 call_skill → 子技能 run_script → 子技能收尾一句。"""
    argv = {f"a{i}": value for i, value in enumerate(args)}
    return [call("call_skill", skill_id=skill, reason="用技能脚本生成成果"),
            call("run_script", skill_id=skill, script_name=script, args=argv),
            reply("脚本跑完了")]


def manifest(*entries: tuple[str, str, str]) -> dict[str, Any]:
    """交付清单。"""
    return {"artifacts": [{"path": p, "name": n, "kind": k} for p, n, k in entries]}


def request(artisan: str, job: str = "job_1", *, inputs: tuple[JobInput, ...] = (),
            expected: tuple[str, ...] = (), sections: tuple[str, ...] = ()) -> RunRequest:
    """一次执行请求（匠人作用域）。"""
    return RunRequest(job_id=JobId(job), attempt=1, artisan_id=artisan, brief="按要求交付",
                      inputs=inputs, expected=expected, required_sections=sections,
                      feedback=None, commission_id="com_1", input_labels=(OWNER_LABEL,),
                      scope=scope_for("own_a", Actor("artisan", artisan)))


class Rig:
    """一套执行器：脚本模型、passthrough 沙盒、临时工作区根。"""

    def __init__(self, tmp: Path, script: list[Any], *, max_bytes: int = 5_000_000) -> None:
        """接好依赖。"""
        self.model = ScriptedModel(script)
        self.sandboxes = PassthroughSandboxProvider()
        self.root = tmp / "work"
        self.executor = SandboxJobExecutor(
            self.sandboxes, PackageRoster(ARTISANS), self.model, workspace_root=self.root,
            python=sys.executable, extra_readable_roots=(), max_output_bytes=max_bytes)

    def ws(self, job: str = "job_1") -> Path:
        """某件派工第一次尝试的工作区。"""
        return self.root / "own_a" / f"{job}-1" / "ws"

    async def run(self, req: RunRequest) -> RunResult:
        """跑一遍（带超时）。"""
        return await asyncio.wait_for(self.executor.run(req), 60)


def _spec_path(rig: Rig, name: str) -> str:
    """沙盒里的绝对路径（passthrough 与宿主同路径）。"""
    return str(rig.ws() / name)


async def test_document_artisan_delivers_docx(tmp_path: Path) -> None:
    """文档匠人跑 build_docx 交 docx；python-docx 打得开；每次模型调用都是 artisan 用途。"""
    rig = Rig(tmp_path, [])
    spec = {"title": "方案", "sections": [{"heading": "背景", "paragraphs": ["正文"]}]}
    rig.model.script = [
        write("outputs/work/spec.json", spec),
        *skill_script("docx-compose", "build_docx", "build", _spec_path(rig, "outputs/work/spec.json"),
                      _spec_path(rig, "outputs/plan.docx")),
        write("outputs/manifest.json", manifest(("outputs/plan.docx", "方案.docx", "docx"))),
        reply("交了一份方案。"),
    ]
    result = await rig.run(request("document", expected=("docx",)))
    assert result.needs is None and result.manifest is not None
    import docx

    document = docx.Document(io.BytesIO(result.files["outputs/plan.docx"]))
    assert any(p.text == "背景" for p in document.paragraphs)
    assert {c.purpose for c in rig.model.calls} == {UsagePurpose.ARTISAN}
    assert {c.commission_id for c in rig.model.calls} == {"com_1"}
    assert not rig.root.joinpath("own_a", "job_1-1").exists()


async def test_sheet_artisan_delivers_xlsx_with_formula_and_png(tmp_path: Path) -> None:
    """表格匠人交带公式的 xlsx 与 png 图。"""
    rig = Rig(tmp_path, [])
    sheet = {"sheet": "销售", "headers": ["月", "额"], "rows": [["1月", 10], ["2月", 20],
                                                              ["合计", "=SUM(B2:B3)"]]}
    chart = {"title": "销售", "labels": ["1月", "2月"], "values": [10, 20]}
    rig.model.script = [
        write("outputs/work/sheet.json", sheet),
        *skill_script("excel-analysis", "excel_tool", "build", _spec_path(rig, "outputs/work/sheet.json"),
                      _spec_path(rig, "outputs/sales.xlsx")),
        write("outputs/work/chart.json", chart),
        *skill_script("chart-render", "render_chart", _spec_path(rig, "outputs/work/chart.json"),
                      _spec_path(rig, "outputs/work/chart.svg"), _spec_path(rig, "outputs/chart.png")),
        write("outputs/manifest.json", manifest(("outputs/sales.xlsx", "销售.xlsx", "xlsx"),
                                                ("outputs/chart.png", "销售图.png", "png"))),
        reply("交了表和图。"),
    ]
    result = await rig.run(request("sheet", expected=("xlsx", "png")))
    import openpyxl  # type: ignore[import-untyped]

    book = openpyxl.load_workbook(io.BytesIO(result.files["outputs/sales.xlsx"]))
    values = [c.value for row in book.active.iter_rows() for c in row]
    assert any(isinstance(v, str) and v.startswith("=") for v in values)
    assert result.files["outputs/chart.png"].startswith(PNG)


async def test_report_artisan_has_required_sections(tmp_path: Path) -> None:
    """报告匠人的 docx 带齐必有章节，经验收的 check 通过。"""
    rig = Rig(tmp_path, [])
    spec = {"title": "季度报告", "sections": [{"heading": "摘要", "paragraphs": ["好"]},
                                           {"heading": "风险", "paragraphs": ["有"]}]}
    rig.model.script = [
        write("outputs/work/spec.json", spec),
        *skill_script("docx-compose", "build_docx", "build", _spec_path(rig, "outputs/work/spec.json"),
                      _spec_path(rig, "outputs/report.docx")),
        write("outputs/manifest.json", manifest(("outputs/report.docx", "报告.docx", "docx"))),
        reply("交了报告。"),
    ]
    req = request("report", expected=("docx",), sections=("摘要", "风险"))
    result = await rig.run(req)
    assert result.manifest is not None
    report, delivered = check(parse_manifest(result.manifest), result.files, expected=("docx",),
                              required_sections=("摘要", "风险"), max_bytes=5_000_000)
    assert report.passed, report.problems
    assert [d.kind for d in delivered] == ["docx"]


async def test_relay_inputs_are_readonly(tmp_path: Path) -> None:
    """上游 png 在 inputs/relay/<id>/ 下且 0o444；主人的文件在 inputs/ 下；消息里列着它们。"""
    rig = Rig(tmp_path, [])
    seen: dict[str, int] = {}

    def look(req: Any) -> ModelResponse:
        """在匠人干活时看一眼工作区里的输入。"""
        for path in (rig.ws() / "inputs").rglob("*"):
            seen[path.relative_to(rig.ws()).as_posix()] = stat.S_IMODE(path.stat().st_mode)
        text = json.dumps(req.messages, ensure_ascii=False)
        assert "inputs/relay/job_up/chart.png" in text and "inputs/材料.md" in text
        return write("outputs/blocked.json", {"needs": "看过了"})

    rig.model.script = [look, reply("停下")]
    inputs = (JobInput("材料.md", "text/markdown", b"# x", None),
              JobInput("chart.png", "image/png", PNG, "job_up"))
    result = await rig.run(request("report", inputs=inputs))
    assert result.needs == "看过了"
    assert seen["inputs/relay/job_up/chart.png"] == 0o444
    assert seen["inputs/材料.md"] == 0o444
    assert seen["inputs/relay"] == 0o555 and seen["inputs/relay/job_up"] == 0o555
    assert not rig.root.joinpath("own_a", "job_1-1").exists()


async def test_blocked_json_becomes_needs(tmp_path: Path) -> None:
    """写了 blocked.json：交回 needs，不导出成果。"""
    rig = Rig(tmp_path, [write("outputs/blocked.json", {"needs": "缺上季度的数据"}),
                         reply("缺材料，停下")])
    result = await rig.run(request("sheet"))
    assert result.needs == "缺上季度的数据"
    assert result.manifest is None and result.files == {}


async def test_no_manifest_returns_empty(tmp_path: Path) -> None:
    """没写清单就收尾：交回空，留给验收判不过。"""
    rig = Rig(tmp_path, [reply("我做完了")])
    result = await rig.run(request("document"))
    assert result.manifest is None and result.files == {} and result.needs is None


async def test_symlink_output_not_exported(tmp_path: Path) -> None:
    """清单列一个指向工作区外的符号链接：导出失败，不读那个文件。"""
    secret = tmp_path / "host_secret.txt"
    secret.write_text("宿主的秘密")
    rig = Rig(tmp_path, [])
    rig.model.script = [
        call("shell_exec", command=f"mkdir -p outputs && ln -s {secret} outputs/leak.md"),
        write("outputs/manifest.json", manifest(("outputs/leak.md", "泄露.md", "md"))),
        reply("交了"),
    ]
    with pytest.raises(SandboxPolicyError):
        await rig.run(request("document"))
    assert secret.read_text() == "宿主的秘密"
    assert not rig.root.joinpath("own_a", "job_1-1").exists()


async def test_output_total_bounded(tmp_path: Path) -> None:
    """成果总字节超过上限：导出失败。"""
    rig = Rig(tmp_path, [write("outputs/a.md", "# 很长\n" + "字" * 2000),
                         write("outputs/manifest.json", manifest(("outputs/a.md", "a.md", "md"))),
                         reply("交了")], max_bytes=1000)
    with pytest.raises(SandboxPolicyError):
        await rig.run(request("document"))


async def test_cancel_kills_process_within_10s(tmp_path: Path) -> None:
    """脚本 sleep 60 时外层取消：10 秒内进程全部退出、工作区已删，取消照样抛出。"""
    rig = Rig(tmp_path, [call("shell_exec", command="sleep 60"), reply("不该到这")])
    task = asyncio.create_task(rig.executor.run(request("document")))

    async def sleeping() -> None:
        """等到 sleep 进程起来。"""
        while not (rig.sandboxes.trackers and rig.sandboxes.trackers[0].processes):
            await asyncio.sleep(0.05)

    await asyncio.wait_for(sleeping(), 30)
    processes = rig.sandboxes.trackers[0].processes
    pids = [pid for p in processes if (pid := getattr(p, "pid", None))]
    started = asyncio.get_running_loop().time()
    task.cancel()
    with pytest.raises(asyncio.CancelledError):
        await asyncio.wait_for(task, 10)
    assert asyncio.get_running_loop().time() - started < 10
    assert all(p.returncode is not None for p in processes)
    for pid in pids:
        assert not _alive(pid)
    assert not rig.root.joinpath("own_a", "job_1-1").exists()


async def test_model_error_reaches_runner(tmp_path: Path) -> None:
    """网关出错：引擎这一轮失败，执行器把网关的原错误交给调度器。"""
    from server.kernel.models.ports import ModelProviderUnavailable

    rig = Rig(tmp_path, [ModelProviderUnavailable("服务商暂时不可用")])
    with pytest.raises(ModelProviderUnavailable):
        await rig.run(request("document"))
    assert not rig.root.joinpath("own_a", "job_1-1").exists()


async def test_secret_input_refused_before_sandbox(tmp_path: Path) -> None:
    """输入标签里有 secret：不开沙盒、不调模型。"""
    from server.kernel.models.ports import SecretInputRefused
    from server.kernel.scope import Compartment, Label

    rig = Rig(tmp_path, [reply("不该到这")])
    req = request("document")
    req = RunRequest(**{**req.__dict__,
                        "input_labels": (Label(Compartment.private(), "owner", "secret"),)})
    with pytest.raises(SecretInputRefused):
        await rig.run(req)
    assert rig.model.calls == [] and rig.sandboxes.opened == []


@pytest.mark.parametrize("artisan", ["document", "sheet", "report"])
async def test_engine_has_no_in_process_file_tools(tmp_path: Path, artisan: str) -> None:
    """引擎给模型的工具里没有进程内的文件工具：读写文件只经沙盒里的进程（红线 1、2）。"""
    rig = Rig(tmp_path, [reply("没什么可做")])
    await rig.run(request(artisan))
    names = {_tool_name(tool) for tool in rig.model.calls[0].request.tools}
    assert "shell_exec" in names
    assert not names & {"file_read", "file_write", "file_edit", "list_dir", "glob", "grep"}


def _tool_name(tool: Any) -> str:
    """工具描述里的名字（兼容平铺与 function 包一层两种形状）。"""
    inner = tool.get("function", tool)
    return str(inner["name"])


def test_production_never_references_passthrough() -> None:
    """生产代码（server/）不引用仅测试的 passthrough 供给方。"""
    found = subprocess.run(["grep", "-rIl", "-e", "passthrough", "-e", "Passthrough",
                            str(REPO / "server")], capture_output=True, text=True, check=False)
    assert found.stdout.strip() == ""


def _alive(pid: int) -> bool:
    """进程还在不在（僵尸算不在）。"""
    try:
        os.kill(pid, 0)
    except ProcessLookupError:
        return False
    return True
