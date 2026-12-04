"""第二版首页整体验收：在 Node 里跑首页整页快照与请求数、顶栏与路由数、四种新卡的无障碍与英文文案的真脚本行为测试。"""

from __future__ import annotations

import shutil
import subprocess
from pathlib import Path

import pytest


@pytest.mark.parametrize("name", ["home"])
def test_v2_behavior(name: str) -> None:
    """验收 2（顶栏与路由）、3（第二版关着时首页逐字不变、只多 1 次判定请求）、21（英文拟稿卡与授权卡）、22（无障碍）。"""
    node = shutil.which("node")
    if node is None:
        pytest.skip("此脚本行为测试需要 Node.js；静态测试不需要")
    result = subprocess.run(
        [node, str(Path(__file__).with_name(f"{name}_behavior.cjs"))],
        capture_output=True, text=True, timeout=120, check=False,
    )
    assert result.returncode == 0, result.stdout + result.stderr
    assert f"{name} behavior passed" in result.stdout, result.stdout + result.stderr
