"""第二版天眼：在 Node 里跑会诊画成一组并行再汇合的步骤的真脚本行为测试。"""

from __future__ import annotations

import shutil
import subprocess
from pathlib import Path

import pytest


@pytest.mark.parametrize("name", ["tianyan"])
def test_v2_behavior(name: str) -> None:
    """验收 20：会诊一组三个分支再汇合；普通视图里没有它。"""
    node = shutil.which("node")
    if node is None:
        pytest.skip("此脚本行为测试需要 Node.js；静态测试不需要")
    result = subprocess.run(
        [node, str(Path(__file__).with_name(f"{name}_behavior.cjs"))],
        capture_output=True, text=True, timeout=180, check=False,
    )
    assert result.returncode == 0, result.stdout + result.stderr
    assert f"{name} behavior passed" in result.stdout, result.stdout + result.stderr
