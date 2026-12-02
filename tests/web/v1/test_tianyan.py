"""天眼：在 Node 里跑整页首页上的天眼真脚本行为测试（验收第 6 节第 8 条）。"""

from __future__ import annotations

import shutil
import subprocess
from pathlib import Path

import pytest


def test_tianyan_behavior() -> None:
    """默认关、打开时写偏好并按需加载、自己的流从头读、按委托分组、步骤图含 relay_from、载荷只当文字、拖时间轴回放、关掉后不留痕。"""
    node = shutil.which("node")
    if node is None:
        pytest.skip("此脚本行为测试需要 Node.js；静态测试不需要")
    result = subprocess.run(
        [node, str(Path(__file__).with_name("tianyan_behavior.cjs"))],
        capture_output=True, text=True, timeout=120, check=False,
    )
    assert result.returncode == 0, result.stdout + result.stderr
    assert "tianyan behavior passed" in result.stdout, result.stdout + result.stderr
