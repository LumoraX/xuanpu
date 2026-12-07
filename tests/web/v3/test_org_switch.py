"""顶栏显式组织切换与第三版关闭零差异行为测试包装器（运行 ``org_switch_behavior.cjs``）。"""

from __future__ import annotations

import shutil
import subprocess
from pathlib import Path

import pytest

SCRIPT = Path(__file__).with_name("org_switch_behavior.cjs")


def test_org_switch_behavior() -> None:
    """运行组织切换与第三版关着零差异行为测试。"""
    node = shutil.which("node")
    if node is None:
        pytest.skip("此行为测试需要 Node.js")
    result = subprocess.run([node, str(SCRIPT)], capture_output=True, text=True, timeout=60, check=False)
    assert result.returncode == 0, result.stdout + result.stderr
