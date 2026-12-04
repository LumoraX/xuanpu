"""第二版界面底座：在 Node 里跑等待行、现时取用、卡片合成、判定卡收尾与语言包并入的真脚本行为测试。"""

from __future__ import annotations

import shutil
import subprocess
from pathlib import Path

import pytest


@pytest.mark.parametrize("name", ["foundation"])
def test_v2_behavior(name: str) -> None:
    """验收 8（等待行）、13（现时取用的合并与限流）、合成的基础、判定卡事件流收尾、第二版语言包键一致与不重名。"""
    node = shutil.which("node")
    if node is None:
        pytest.skip("此脚本行为测试需要 Node.js；静态测试不需要")
    result = subprocess.run(
        [node, str(Path(__file__).with_name(f"{name}_behavior.cjs"))],
        capture_output=True, text=True, timeout=120, check=False,
    )
    assert result.returncode == 0, result.stdout + result.stderr
    assert f"{name} behavior passed" in result.stdout, result.stdout + result.stderr
