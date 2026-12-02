"""``real_model`` 标记：没给 ``--real-model`` 时真实模型用例全部跳过，并写明原因。"""

from __future__ import annotations

import subprocess
import sys
from pathlib import Path

ROOT = Path(__file__).resolve().parents[2]


def test_real_tests_skipped_without_option() -> None:
    """单独收集 tests/evals/real：全部跳过，原因以 [real_model] 开头。"""
    done = subprocess.run(  # noqa: S603 —— 参数全部来自测试代码
        [sys.executable, "-m", "pytest", "-q", "-rs", "-p", "no:cacheprovider",
         "tests/evals/real"], cwd=ROOT, capture_output=True, text=True, timeout=120, check=False)
    assert done.returncode == 0, done.stdout + done.stderr
    assert "1 skipped" in done.stdout
    assert "[real_model] 没给 --real-model" in done.stdout


def test_real_option_registered_when_evals_dir_given(tmp_path: Path) -> None:
    """给了 --real-model：选项被认得（配置文件不存在时用例报错，而不是选项不认识）。"""
    missing = tmp_path / "nope.yaml"
    done = subprocess.run(  # noqa: S603 —— 参数全部来自测试代码
        [sys.executable, "-m", "pytest", "-q", "-p", "no:cacheprovider", "tests/evals/real",
         f"--real-model={missing}"], cwd=ROOT, capture_output=True, text=True, timeout=120,
        check=False)
    assert "unrecognized arguments" not in done.stderr
    assert "FileNotFoundError" in done.stdout or "error" in done.stdout.lower()
