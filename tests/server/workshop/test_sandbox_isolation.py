"""匠人沙盒的隔离：用真的本机后端（seatbelt / bubblewrap）。套不上沙盒的环境由标记跳过。

每个用例让匠人用 shell_exec 跑一段 Python 探测，把探测结果写进 ``outputs/blocked.json``，
执行器把它当 ``needs`` 交回，测试据此判断。
"""

from __future__ import annotations

import asyncio
import shlex
import sys
from pathlib import Path
from typing import TYPE_CHECKING

import pytest

from server.contexts.workshop.adapters.roster import PackageRoster
from server.contexts.workshop.adapters.sandbox_runner import SandboxJobExecutor
from server.contexts.workshop.api import JobId
from server.contexts.workshop.application.ports import RunRequest
from server.kernel.runtime.sandbox import LocalSandboxProvider
from server.kernel.scope import OWNER_LABEL, Actor
from tests.fakes.models import ScriptedModel, reply
from tests.fakes.scope import scope_for
from tests.server.workshop.test_sandbox_runner import call

if TYPE_CHECKING:
    from server.contexts.workshop.application.ports import RunResult

pytestmark = pytest.mark.sandbox

ARTISANS = Path(__file__).resolve().parents[3] / "plugins" / "artisans"
_PYTHON_ROOTS = tuple(Path(p).resolve() for p in {sys.prefix, sys.base_prefix})

_PROBE = """
import json, sys
def probe(fn):
    try:
        fn()
        return "ok"
    except Exception as exc:
        return type(exc).__name__
{body}
open("outputs/blocked.json", "w").write(json.dumps({{"needs": result}}))
"""


def _probe_command(body: str) -> str:
    """一条 shell 命令：在工作区里建 outputs/，跑探测脚本。"""
    script = _PROBE.format(body=body)
    return f"mkdir -p outputs && {shlex.quote(sys.executable)} -c {shlex.quote(script)}"


def _executor(root: Path, model: ScriptedModel) -> SandboxJobExecutor:
    """用真本机沙盒的执行器；解释器所在目录额外可读。"""
    return SandboxJobExecutor(LocalSandboxProvider(), PackageRoster(ARTISANS), model,
                              workspace_root=root, python=sys.executable,
                              extra_readable_roots=_PYTHON_ROOTS, max_output_bytes=1_000_000)


def _request(job: str) -> RunRequest:
    """一次文档匠人的执行请求。"""
    return RunRequest(job_id=JobId(job), attempt=1, artisan_id="document", brief="探测",
                      inputs=(), expected=(), required_sections=(), feedback=None,
                      commission_id="com_1", input_labels=(OWNER_LABEL,),
                      scope=scope_for("own_a", Actor("artisan", "document")))


async def _probe(root: Path, job: str, body: str) -> RunResult:
    """在沙盒里跑一段探测，交回结果。"""
    model = ScriptedModel([call("shell_exec", command=_probe_command(body)), reply("探测完了")])
    return await asyncio.wait_for(_executor(root, model).run(_request(job)), 60)


async def test_artisan_script_has_no_network(tmp_path: Path) -> None:
    """沙盒里连 pypi.org:443 失败。"""
    body = ("import socket\n"
            "result = probe(lambda: socket.create_connection(('pypi.org', 443), timeout=5))")
    result = await _probe(tmp_path / "work", "job_net", body)
    assert result.needs is not None and result.needs != "ok", result.needs


async def test_cannot_read_outside_workspace_and_inputs(tmp_path: Path) -> None:
    """读宿主的 ~/.ssh 与数据目录（工作区外）都失败。"""
    data = tmp_path / "data"
    data.mkdir()
    (data / "owner.db").write_text("别的主人的数据")
    ssh = Path.home() / ".ssh"
    body = (f"r1 = probe(lambda: __import__('os').listdir({str(ssh)!r}))\n"
            f"r2 = probe(lambda: open({str(data / 'owner.db')!r}).read())\n"
            "result = r1 + '|' + r2")
    result = await _probe(tmp_path / "work", "job_read", body)
    assert result.needs is not None
    home, owner = result.needs.split("|")
    assert home != "ok" and owner != "ok", result.needs


async def test_parallel_jobs_cannot_read_each_other(tmp_path: Path) -> None:
    """两件同时跑，各自写下标记、再读对方工作区里的标记，都失败。"""
    root = tmp_path / "work"

    def body(other: str) -> str:
        """写自己的标记，等一会儿，再读对方的。"""
        theirs = root / "own_a" / f"{other}-1" / "ws" / "outputs" / "marker.txt"
        return ("import time\n"
                "open('outputs/marker.txt', 'w').write('mine')\n"
                "time.sleep(2)\n"
                f"result = probe(lambda: open({str(theirs)!r}).read())")

    first, second = await asyncio.gather(_probe(root, "job_a", body("job_b")),
                                         _probe(root, "job_b", body("job_a")))
    assert first.needs not in (None, "ok"), first.needs
    assert second.needs not in (None, "ok"), second.needs
    assert {first.needs, second.needs} <= {"PermissionError", "OSError"}
