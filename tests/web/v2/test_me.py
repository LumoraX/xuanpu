"""第二版「我」：在 Node 里跑名字页署名预览与久不回块、退出与注销前忘掉本机推送、用量第六种用途的真脚本行为测试。"""

from __future__ import annotations

import shutil
import subprocess
from pathlib import Path

import pytest


@pytest.mark.parametrize("name", ["me"])
def test_v2_behavior(name: str) -> None:
    """验收 18（署名预览与久不回）、19（退出与注销前 forgetDevice）；第一版模式下八页与改动前逐字相同。"""
    node = shutil.which("node")
    if node is None:
        pytest.skip("此脚本行为测试需要 Node.js；静态测试不需要")
    result = subprocess.run(
        [node, str(Path(__file__).with_name(f"{name}_behavior.cjs"))],
        capture_output=True, text=True, timeout=180, check=False,
    )
    assert result.returncode == 0, result.stdout + result.stderr
    assert f"{name} behavior passed" in result.stdout, result.stdout + result.stderr
