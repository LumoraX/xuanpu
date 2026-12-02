"""概览：在 Node 里跑整页首页上的概览真脚本行为测试。"""

from __future__ import annotations

import shutil
import subprocess
from pathlib import Path

import pytest


@pytest.mark.parametrize("name", ["overview"])
def test_overview_behavior(name: str) -> None:
    """四块归位、通知只在通知块、拍板、暂时取不到、节流、紧急置顶与徽标、密钥提示、取不到时的说明、回来时新增排前、标题只当文字。"""
    node = shutil.which("node")
    if node is None:
        pytest.skip("此脚本行为测试需要 Node.js；静态测试不需要")
    result = subprocess.run(
        [node, str(Path(__file__).with_name(f"{name}_behavior.cjs"))],
        capture_output=True, text=True, timeout=120, check=False,
    )
    assert result.returncode == 0, result.stdout + result.stderr
    assert f"{name} behavior passed" in result.stdout, result.stdout + result.stderr
