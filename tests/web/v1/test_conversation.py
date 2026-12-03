"""一场对话：在 Node 里跑事件流、对话、输入三份真脚本行为测试。"""

from __future__ import annotations

import shutil
import subprocess
from pathlib import Path

import pytest


@pytest.mark.parametrize("name", ["stream", "conversation", "composer"])
def test_conversation_behavior(name: str) -> None:
    """事件流的去重、重连与退避；对话的翻页、搜索定位、卡片与只当文字；输入的发送中、回执、重试与文件限额。"""
    node = shutil.which("node")
    if node is None:
        pytest.skip("此脚本行为测试需要 Node.js；静态测试不需要")
    result = subprocess.run(
        [node, str(Path(__file__).with_name(f"{name}_behavior.cjs"))],
        capture_output=True, text=True, timeout=120, check=False,
    )
    assert result.returncode == 0, result.stdout + result.stderr
    assert f"{name} behavior passed" in result.stdout, result.stdout + result.stderr
