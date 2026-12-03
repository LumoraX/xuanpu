"""外部服务标记与探测的测试：标记都已注册，探测函数快速返回。"""

from __future__ import annotations

import os
import subprocess
import sys
import time
from pathlib import Path

import pytest

from tests.probes import (
    probe_docker,
    probe_local_port,
    probe_network,
    probe_postgres,
    probe_sandbox,
)


def test_markers_registered(pytestconfig: pytest.Config) -> None:
    """所有外部服务标记都在 pyproject 里注册过（避免拼错的标记悄悄失效）。"""
    registered = {m.split(":")[0] for m in pytestconfig.getini("markers")}
    assert {"postgres", "docker", "local_port", "network", "sandbox", "external_repo", "finance", "real_model"} <= registered


def test_local_port_probe_is_fast() -> None:
    """本机端口探测不得挂住：沙盒禁止监听时要在两秒内返回原因。"""
    started = time.monotonic()
    result = probe_local_port()
    assert time.monotonic() - started < 2.0
    assert result is None or isinstance(result, str)


@pytest.mark.parametrize("probe", [probe_postgres, probe_docker, probe_network, probe_sandbox])
def test_probes_return_reason_or_none(probe: object) -> None:
    """其余探测也在限定时间内返回 None（可用）或跳过原因。"""
    started = time.monotonic()
    result = probe()  # type: ignore[operator]
    assert time.monotonic() - started < 10.0
    assert result is None or (isinstance(result, str) and result)


def test_postgres_probe_reads_unix_socket_dsn(monkeypatch: pytest.MonkeyPatch, tmp_path: object) -> None:
    """DSN 用 libpq 写法经 Unix 套接字连（``?host=/目录&port=端口``）时，探的是那个套接字，不是 127.0.0.1:5432。"""
    monkeypatch.setenv("XUANPU_TEST_PG_DSN", f"postgresql://postgres@/test?host={tmp_path}&port=55432")
    reason = probe_postgres()
    assert reason is not None
    assert f"{tmp_path}/.s.PGSQL.55432" in reason
    assert "127.0.0.1" not in reason


@pytest.mark.local_port
def test_postgres_probe_accepts_listening_unix_socket(monkeypatch: pytest.MonkeyPatch) -> None:
    """套接字目录里真有服务在听时，探测判定可用。"""
    import socket
    import tempfile

    # Unix 套接字路径有长度上限（macOS 104 字节），用系统临时目录下的短目录
    directory = tempfile.mkdtemp(prefix="pg")
    with socket.socket(socket.AF_UNIX, socket.SOCK_STREAM) as server:
        server.bind(f"{directory}/.s.PGSQL.55432")
        server.listen(1)
        monkeypatch.setenv("XUANPU_TEST_PG_DSN", f"postgresql://postgres@/test?host={directory}&port=55432")
        assert probe_postgres() is None


# --- XUANPU_TEST_REQUIRE：必需的服务探测不到时失败而不是跳过 ---

_REPO = Path(__file__).resolve().parents[2]

_SAMPLE = '''
import pytest


@pytest.mark.postgres
def test_needs_postgres():
    """只带 postgres 标记的样例用例。"""
'''


def _run_sample(tmp_path: Path, require: str | None) -> subprocess.CompletedProcess[str]:
    """在独立进程里用本仓的 tests/conftest.py 跑一条带 postgres 标记的样例。

    DSN 指向一个不存在的 Unix 套接字，postgres 探测必然给出原因，结果与本机有没有数据库无关。
    """
    sample = tmp_path / "test_sample.py"
    sample.write_text(_SAMPLE, encoding="utf-8")
    env = {k: v for k, v in os.environ.items() if k != "XUANPU_TEST_REQUIRE"}
    env["XUANPU_TEST_PG_DSN"] = f"postgresql://postgres@/test?host={tmp_path}/nosock&port=1"
    if require is not None:
        env["XUANPU_TEST_REQUIRE"] = require
    return subprocess.run(  # noqa: S603 —— 参数固定
        [sys.executable, "-m", "pytest", "-c", str(_REPO / "pyproject.toml"), "-p", "tests.conftest",
         "-p", "no:cacheprovider", "-q", "-rfs", str(sample)],
        cwd=_REPO, env=env, capture_output=True, text=True, timeout=60, check=False,
    )


def test_require_unset_keeps_skipping(tmp_path: Path) -> None:
    """不设 XUANPU_TEST_REQUIRE：服务探测不到照旧跳过并写明原因。"""
    done = _run_sample(tmp_path, None)
    assert done.returncode == 0, done.stdout + done.stderr
    assert "1 skipped" in done.stdout
    assert "[postgres]" in done.stdout


def test_require_turns_skip_into_failure(tmp_path: Path) -> None:
    """要求 postgres 而它探测不到：用例在 setup 阶段失败（pytest 记为 error），退出码 1，原因带探测给的原因。

    放在 setup 阶段而不是用例本体，是因为要先于 ``postgres_dsn`` 等夹具自己的跳过生效。
    """
    done = _run_sample(tmp_path, "postgres, sandbox")
    assert done.returncode == 1, done.stdout + done.stderr
    assert "1 error" in done.stdout
    assert "skipped" not in done.stdout
    assert "XUANPU_TEST_REQUIRE 要求此服务可用" in done.stdout
    assert f"{tmp_path}/nosock/.s.PGSQL.1" in done.stdout


def test_require_rejects_unknown_marker(tmp_path: Path) -> None:
    """标记名写错是用法错误（退出码 4），不会悄悄当作没要求。"""
    done = _run_sample(tmp_path, "postgre")
    assert done.returncode == 4, done.stdout + done.stderr
    assert "不认识的标记：postgre" in done.stdout + done.stderr


def test_child_pythonpath_puts_tree_root_first(tmp_path: Path) -> None:
    """子进程的 ``PYTHONPATH`` 以本树根目录打头；已在其中时不重复加。"""
    from tests.conftest import child_pythonpath

    root = tmp_path / "tree"
    assert child_pythonpath("", root) == str(root)
    assert child_pythonpath(f"/a{os.pathsep}/b", root) == os.pathsep.join([str(root), "/a", "/b"])
    already = os.pathsep.join(["/a", str(root)])
    assert child_pythonpath(already, root) == already


def test_child_processes_import_this_tree() -> None:
    """测试会话里起的 Python 子进程导入的 ``tests`` 包就是本树的（git 工作树里也不落到主仓库）。"""
    code = "import tests.probes, sys; sys.stdout.write(tests.probes.__file__)"
    out = subprocess.run([sys.executable, "-c", code], capture_output=True, text=True, check=True, timeout=60)  # noqa: S603
    assert Path(out.stdout).resolve() == _REPO / "tests" / "probes.py"
