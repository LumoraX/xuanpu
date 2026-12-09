"""断网沙盒单测执行器 ``IsolatedPytestRunner``（实现 ``SandboxTestRunner``；M2）。

严格执行红线 1 与 M2 验收第 4 条：
- 草稿代码永不在宿主进程内 ``import``；
- 通过 ``LocalSandboxProvider`` 开启 ``network=False``、无宿主环境变量、只读挂载待测包、独立临时工作区的沙盒；
- 独立进程组内运行 ``pytest -q``，超时用 ``os.killpg`` 全杀整个进程树，杜绝孙进程残留；
- 收集到的测试用例数 ``total == 0`` 时强制 ``passed=False``。
"""

from __future__ import annotations

import asyncio
import importlib.util
import re
import shlex
import shutil
import sys
import tempfile
import time
from pathlib import Path
from typing import TYPE_CHECKING

import taifeng

from server.kernel.plugins.ports import SandboxTestResult
from server.kernel.runtime.sandbox import LocalSandboxProvider, run_with_timeout

if TYPE_CHECKING:
    from server.kernel.scope import Scope

_SUMMARY_ITEM = re.compile(r"(\d+)\s+(passed|failed|errors?|skipped|xfailed|xpassed)\b")
_MAX_SUMMARY_CHARS = 400


def _python_runtime_roots() -> tuple[Path, ...]:
    """沙盒里跑 pytest 所需的只读 Python 解释器与依赖目录（不含宿主数据目录与用户目录）。"""
    candidates = [
        Path(sys.executable).resolve().parent.parent,
        Path(sys.prefix).resolve(),
        Path(sys.base_prefix).resolve(),
    ]
    spec = importlib.util.find_spec("pytest")
    if spec is not None and spec.origin is not None:
        candidates.append(Path(spec.origin).resolve().parent.parent)
    roots: list[Path] = []
    for path in candidates:
        if path.exists() and path not in roots:
            roots.append(path)
    return tuple(roots)


def parse_pytest_counts(output: str) -> tuple[int, int]:
    """从 ``pytest -q`` 输出里解析 ``(total, failed)``；无测试时交回 ``(0, 0)``。"""
    counts: dict[str, int] = {}
    for line in reversed(output.splitlines()):
        matches = _SUMMARY_ITEM.findall(line)
        if matches:
            for num_str, kind in matches:
                key = "error" if kind.startswith("error") else kind
                counts[key] = counts.get(key, 0) + int(num_str)
            break
    passed = counts.get("passed", 0)
    failed = counts.get("failed", 0) + counts.get("error", 0)
    other = counts.get("skipped", 0) + counts.get("xfailed", 0) + counts.get("xpassed", 0)
    total = passed + failed + other
    return total, failed


def _sanitize_summary(text: str, *, fallback: str) -> str:
    """将 pytest 输出压缩为不超过 400 字的脱敏摘要。"""
    lines = [line.strip() for line in text.splitlines() if line.strip()]
    if not lines:
        return fallback[:_MAX_SUMMARY_CHARS]
    tail = " | ".join(lines[-4:])
    return tail[:_MAX_SUMMARY_CHARS]


class IsolatedPytestRunner:
    """断网隔离沙盒里的 ``SandboxTestRunner`` 真实现。"""

    def __init__(
        self,
        *,
        sandboxes: LocalSandboxProvider | None = None,
        python: str = sys.executable,
        workspace_root: Path | None = None,
        unreadable_roots: tuple[Path, ...] = (),
        extra_readable_roots: tuple[Path, ...] = (),
    ) -> None:
        """注入沙盒供给方、Python 解释器路径、临时工作区根与额外可读/禁止目录。"""
        self._sandboxes = sandboxes or LocalSandboxProvider()
        self._python = python
        self._workspace_root = workspace_root
        self._unreadable_roots = unreadable_roots
        self._extra_readable_roots = extra_readable_roots

    async def run_pytest(
        self, scope: Scope, package_dir: Path, *, timeout_seconds: int = 30
    ) -> SandboxTestResult:
        """在断网、剥离宿主环境变量的隔离沙盒内运行 ``package_dir`` 里的 ``pytest -q``。"""
        del scope
        pkg_root = package_dir.resolve()
        started = time.monotonic()
        workdir = await asyncio.to_thread(self._make_workdir)
        handle = None
        try:
            readable = (*_python_runtime_roots(), *self._extra_readable_roots, pkg_root)
            handle = await self._sandboxes.open_directory(
                workdir,
                readable_roots=readable,
                unreadable_roots=self._unreadable_roots,
                network=False,
            )
            env = handle.process_env()
            env["PYTHONDONTWRITEBYTECODE"] = "1"
            env["PYTHONPATH"] = str(pkg_root)
            argv = [
                self._python,
                "-m",
                "pytest",
                "-q",
                "--no-header",
                "--tb=short",
                "-p",
                "no:cacheprovider",
                "--noconftest",
                f"--rootdir={pkg_root}",
                ".",
            ]
            spec = taifeng.CommandSpec(
                command=" ".join(shlex.quote(arg) for arg in argv),
                shell=False,
                cwd=str(pkg_root),
                env=env,
                stdin=False,
            )
            code, stdout, stderr, timed_out = await run_with_timeout(
                handle.executor, spec, timeout_seconds=float(timeout_seconds)
            )
        finally:
            if handle is not None:
                await handle.close()
            await asyncio.to_thread(shutil.rmtree, workdir, True)

        duration_ms = int((time.monotonic() - started) * 1000)
        if timed_out:
            return SandboxTestResult(
                passed=False,
                total=0,
                failed=0,
                duration_ms=duration_ms,
                summary=f"沙盒单测超时（>{timeout_seconds}s），已强杀进程树",
            )

        combined = (stdout.decode("utf-8", errors="replace") + "\n" + stderr.decode("utf-8", errors="replace")).strip()
        total, failed = parse_pytest_counts(combined)
        if total == 0:
            # 收集到 0 条测试（exit code 5 或收集失败）：强制判 False
            fallback = "没有收集到测试" if code == 5 else f"单测未收集到用例（退出码 {code}）"
            summary = _sanitize_summary(combined, fallback=fallback) if code != 5 else fallback
            return SandboxTestResult(
                passed=False,
                total=0,
                failed=failed,
                duration_ms=duration_ms,
                summary=summary[:_MAX_SUMMARY_CHARS],
            )
        passed = code == 0 and failed == 0
        fallback = f"{total} 条测试，{failed} 条失败"
        return SandboxTestResult(
            passed=passed,
            total=total,
            failed=failed,
            duration_ms=duration_ms,
            summary=_sanitize_summary(combined, fallback=fallback),
        )

    def _make_workdir(self) -> Path:
        """为当次沙盒单测建独立临时工作目录。"""
        if self._workspace_root is not None:
            self._workspace_root.mkdir(parents=True, exist_ok=True)
            return Path(tempfile.mkdtemp(prefix="pytest_sbx_", dir=str(self._workspace_root)))
        return Path(tempfile.mkdtemp(prefix="xuanpu_pytest_sbx_"))
