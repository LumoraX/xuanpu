"""第二版概览「等我」：在 Node 里跑并取判定与盯守、等待行、按钮名、看拟稿、到点也别自己办、排序、去定、锚点的真脚本行为测试。"""

from __future__ import annotations

import shutil
import subprocess
from pathlib import Path

import pytest


@pytest.mark.parametrize("name", ["overview"])
def test_v2_behavior(name: str) -> None:
    """验收 9（「等我」）、10（到点也别自己办）、11（锚点）；第一版形状下概览逐字不变。"""
    node = shutil.which("node")
    if node is None:
        pytest.skip("此脚本行为测试需要 Node.js；静态测试不需要")
    result = subprocess.run(
        [node, str(Path(__file__).with_name(f"{name}_behavior.cjs"))],
        capture_output=True, text=True, timeout=120, check=False,
    )
    assert result.returncode == 0, result.stdout + result.stderr
    assert f"{name} behavior passed" in result.stdout, result.stdout + result.stderr
