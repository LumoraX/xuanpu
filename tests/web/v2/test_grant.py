"""第二版授权卡与授权面板：在 Node 里跑四行范围、按状态的按钮、收回二次确认、延期日期框、用过几次、事件重取、中英文与外来复述只当文字的真脚本行为测试。"""

from __future__ import annotations

import shutil
import subprocess
from pathlib import Path

import pytest


@pytest.mark.parametrize("name", ["grant"])
def test_v2_behavior(name: str) -> None:
    """验收 12（授权卡）。"""
    node = shutil.which("node")
    if node is None:
        pytest.skip("此脚本行为测试需要 Node.js；静态测试不需要")
    result = subprocess.run(
        [node, str(Path(__file__).with_name(f"{name}_behavior.cjs"))],
        capture_output=True, text=True, timeout=120, check=False,
    )
    assert result.returncode == 0, result.stdout + result.stderr
    assert f"{name} behavior passed" in result.stdout, result.stdout + result.stderr
