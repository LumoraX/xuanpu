"""第二版拟稿卡与拟稿面板：在 Node 里跑合成、按钮表、改稿与冲突、署名行、invite_reply 只读、外来正文只当文字的真脚本行为测试。"""

from __future__ import annotations

import shutil
import subprocess
from pathlib import Path

import pytest


@pytest.mark.parametrize("name", ["draft"])
def test_v2_behavior(name: str) -> None:
    """验收 4（合成）、5（拟稿按钮表）、6（改稿与冲突）、7（署名中英文）。"""
    node = shutil.which("node")
    if node is None:
        pytest.skip("此脚本行为测试需要 Node.js；静态测试不需要")
    result = subprocess.run(
        [node, str(Path(__file__).with_name(f"{name}_behavior.cjs"))],
        capture_output=True, text=True, timeout=120, check=False,
    )
    assert result.returncode == 0, result.stdout + result.stderr
    assert f"{name} behavior passed" in result.stdout, result.stdout + result.stderr
