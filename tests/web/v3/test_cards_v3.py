"""第三版四张对话新卡与无障碍行为测试包装器（运行 ``cards_v3_behavior.cjs``）。"""

from __future__ import annotations

import shutil
import subprocess
from pathlib import Path

import pytest

SCRIPT = Path(__file__).with_name("cards_v3_behavior.cjs")


def test_v3_cards_behavior() -> None:
    """运行四张第三版新卡行为与无障碍测试。"""
    node = shutil.which("node")
    if node is None:
        pytest.skip("此行为测试需要 Node.js")
    result = subprocess.run([node, str(SCRIPT)], capture_output=True, text=True, timeout=60, check=False)
    assert result.returncode == 0, result.stdout + result.stderr
