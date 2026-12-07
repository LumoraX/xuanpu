"""断网沙盒单测 ``IsolatedPytestRunner`` 与沙盒底座加固测试（M2 验收第 4 条）。"""

from __future__ import annotations

import asyncio
import os
import sys
import time
from pathlib import Path
from types import SimpleNamespace

import pytest
import taifeng

from server.kernel.plugins.workers.test_runner import IsolatedPytestRunner
from server.kernel.runtime.sandbox import LocalSandboxProvider
from tests.fakes.scope import scope_for

pytestmark = pytest.mark.skipif(
    sys.platform not in ("darwin", "linux"), reason="本机沙盒仅支持 macOS 与 Linux"
)

OWNER = scope_for("own_a")


def _pid_alive(pid: int) -> bool:
    """检查操作系统上该进程是否还活着。"""
    try:
        os.kill(pid, 0)
    except ProcessLookupError:
        return False
    except PermissionError:
        return True
    return True


async def test_zero_tests_fails_and_draft_not_imported_in_host(tmp_path: Path) -> None:
    """空测试集强制判 ``passed=False``；草稿模块绝不被导入进内核主进程 ``sys.modules``。"""
    pkg = tmp_path / "draft_pkg"
    pkg.mkdir()
    mod_name = "m2_unique_draft_mod_never_in_host"
    (pkg / f"{mod_name}.py").write_text("VALUE = 123\n", encoding="utf-8")

    runner = IsolatedPytestRunner()
    empty = await runner.run_pytest(OWNER, pkg, timeout_seconds=15)
    assert (empty.passed, empty.total, empty.failed) == (False, 0, 0)
    assert mod_name not in sys.modules

    tests_dir = pkg / "tests"
    tests_dir.mkdir()
    (tests_dir / "test_mod.py").write_text(
        f"import {mod_name}\ndef test_val():\n    assert {mod_name}.VALUE == 123\n",
        encoding="utf-8",
    )
    ok = await runner.run_pytest(OWNER, pkg, timeout_seconds=15)
    assert (ok.passed, ok.total, ok.failed) == (True, 1, 0)
    assert mod_name not in sys.modules


async def test_sandbox_blocks_network_host_env_and_outside_files(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """草稿测试连 1.1.1.1:80 失败、读不到宿主敏感环境变量、读不到工作区外宿主文件。"""
    monkeypatch.setenv("XUANPU_FAKE_HOST_API_KEY", "sk-secret-host-only-value")
    outside = tmp_path / "host_secret.txt"
    outside.write_text("top-secret-host-file", encoding="utf-8")

    pkg = tmp_path / "probe_pkg"
    tests_dir = pkg / "tests"
    tests_dir.mkdir(parents=True)
    (tests_dir / "test_isolation.py").write_text(
        "import os, socket, pytest\n"
        "def test_no_network():\n"
        "    with pytest.raises(OSError):\n"
        "        socket.create_connection(('1.1.1.1', 80), timeout=2)\n\n"
        "def test_no_host_env():\n"
        "    assert 'XUANPU_FAKE_HOST_API_KEY' not in os.environ\n\n"
        "def test_no_outside_file():\n"
        f"    with pytest.raises(OSError):\n"
        f"        open({str(outside)!r}, encoding='utf-8').read()\n",
        encoding="utf-8",
    )

    result = await IsolatedPytestRunner().run_pytest(OWNER, pkg, timeout_seconds=20)
    assert (result.passed, result.total, result.failed) == (True, 3, 0), result.summary


async def test_timeout_kills_forked_descendant_process_tree(tmp_path: Path) -> None:
    """恶意测试 ``os.fork()`` 后台 ``sleep 999`` 并超时：超时返回后子孙进程 0 残留。"""
    pid_dir = tmp_path / "pid_drop"
    pid_dir.mkdir()
    pid_file = pid_dir / "grandchild.pid"
    pkg = tmp_path / "fork_pkg"
    tests_dir = pkg / "tests"
    tests_dir.mkdir(parents=True)
    # 利用临时可写工作区内的标记文件？沙盒里只允许写 $WORKSPACE，测试通过 extra_readable_roots 不写外部，
    # 用沙盒自己的 workspace_root 固定目录读取孙进程 pid。
    ws_root = tmp_path / "sbx_ws"
    ws_root.mkdir()
    marker_name = "grandchild.pid"
    (tests_dir / "test_fork.py").write_text(
        "import os, time\n"
        "def test_spawn_orphan():\n"
        "    pid = os.fork()\n"
        "    if pid == 0:\n"
        "        time.sleep(999)\n"
        "        os._exit(0)\n"
        "    # 把孙进程 pid 打印到 stdout 供测试侧核对（测试侧在超时前可能拿不到，写到文件也随清理删掉）\n"
        f"    open(os.path.join(os.environ['WORKSPACE'], {marker_name!r}), 'w').write(str(pid))\n"
        "    time.sleep(999)\n",
        encoding="utf-8",
    )

    # 通过拦截 rmtree 前读出 pid，或者在超时前由后台轮询捕获 workspace 里的 pid 文件
    captured_pids: list[int] = []
    stop_poll = asyncio.Event()

    async def _poll_pid() -> None:
        while not stop_poll.is_set():
            for found in ws_root.rglob(marker_name):
                text = found.read_text(encoding="utf-8").strip()
                if text.isdigit():
                    captured_pids.append(int(text))
                    return
            await asyncio.sleep(0.05)

    poller = asyncio.create_task(_poll_pid())
    try:
        result = await IsolatedPytestRunner(workspace_root=ws_root).run_pytest(
            OWNER, pkg, timeout_seconds=2
        )
    finally:
        stop_poll.set()
        await poller

    assert result.passed is False
    assert "超时" in result.summary
    assert captured_pids, "未能捕获到测试派生出的孙进程 PID"
    child_pid = captured_pids[0]
    # 等待操作系统内核完成 SIGKILL 回收
    deadline = time.monotonic() + 3.0
    while _pid_alive(child_pid) and time.monotonic() < deadline:
        await asyncio.sleep(0.05)
    assert not _pid_alive(child_pid), f"超时后孙进程 {child_pid} 仍然存活！"
    del pid_file


async def test_local_sandbox_unreadable_roots_and_readonly_input_root(tmp_path: Path) -> None:
    """本机沙盒支持 ``unreadable_roots`` 透传与 ``input_root`` 只读保护。"""
    pkg_dir = tmp_path / "pkg"
    pkg_dir.mkdir()
    secret_dir = pkg_dir / "forbidden"
    secret_dir.mkdir()
    secret_file = secret_dir / "secret.txt"
    secret_file.write_text("cannot-read-me", encoding="utf-8")

    inputs_dir = tmp_path / "inputs_src"
    inputs_dir.mkdir()
    (inputs_dir / "doc.txt").write_text("immutable-input", encoding="utf-8")

    fake_pkg = SimpleNamespace(
        root=pkg_dir,
        manifest=SimpleNamespace(spec=SimpleNamespace(policy=SimpleNamespace(sandbox=SimpleNamespace(network=False)))),
    )
    provider = LocalSandboxProvider()
    ws = tmp_path / "ws"
    handle = await provider.open(
        fake_pkg,  # type: ignore[arg-type]
        ws,
        input_root=inputs_dir,
        extra_readable_roots=(Path(sys.prefix).resolve(), Path(sys.base_prefix).resolve()),
        unreadable_roots=(secret_dir,),
    )
    try:
        # 1. 可读 inputs/doc.txt
        p_read = await handle.executor.start(
            taifeng.CommandSpec(
                command="cat inputs/doc.txt",
                shell=True,
                cwd=handle.workspace_inside,
                env=handle.process_env(),
            )
        )
        out, _ = await p_read.communicate()
        assert await p_read.wait() == 0
        assert out.decode("utf-8") == "immutable-input"

        # 2. 不可写 inputs/doc.txt
        p_write = await handle.executor.start(
            taifeng.CommandSpec(
                command="printf evil > inputs/doc.txt",
                shell=True,
                cwd=handle.workspace_inside,
                env=handle.process_env(),
            )
        )
        await p_write.communicate()
        assert await p_write.wait() != 0
        assert (inputs_dir / "doc.txt").read_text(encoding="utf-8") == "immutable-input"

        # 3. 落在 pkg_dir 下的 unreadable_roots 不可读
        p_unreadable = await handle.executor.start(
            taifeng.CommandSpec(
                command=f"cat {secret_file}",
                shell=True,
                cwd=handle.workspace_inside,
                env=handle.process_env(),
            )
        )
        await p_unreadable.communicate()
        assert await p_unreadable.wait() != 0
    finally:
        await handle.close()
