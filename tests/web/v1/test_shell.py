"""第一版主壳：在 Node 里跑真脚本，检查语言、请求、路由、按需加载与拒绝被嵌入。"""

from __future__ import annotations

import shutil
import subprocess
from pathlib import Path

import pytest


def test_shell_behavior() -> None:
    """语言选择三种情形、请求头与错误信封、401 转 /login、/more 与 /me 按需加载、首页挂载点、嵌入时拒绝渲染。"""
    node = shutil.which("node")
    if node is None:
        pytest.skip("此脚本行为测试需要 Node.js；静态测试不需要")
    result = subprocess.run(
        [node, str(Path(__file__).with_name("shell_behavior.cjs"))],
        capture_output=True, text=True, timeout=60, check=False,
    )
    assert result.returncode == 0, result.stdout + result.stderr
    assert "shell behavior passed" in result.stdout, result.stdout + result.stderr
