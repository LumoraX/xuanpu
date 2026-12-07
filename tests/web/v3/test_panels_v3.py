"""市场/插件/卸载/组织目标/脱敏分享/第三方皮肤沙盒行为测试包装器（运行 ``panels_v3_behavior.cjs``）。"""

from __future__ import annotations

import shutil
import subprocess
from pathlib import Path

import pytest

SCRIPT = Path(__file__).with_name("panels_v3_behavior.cjs")


def test_v3_panels_behavior() -> None:
    """运行第三版按需面板、脱敏分享与沙盒皮肤行为测试。"""
    node = shutil.which("node")
    if node is None:
        pytest.skip("此行为测试需要 Node.js")
    result = subprocess.run([node, str(SCRIPT)], capture_output=True, text=True, timeout=60, check=False)
    assert result.returncode == 0, result.stdout + result.stderr
