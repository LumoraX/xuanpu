"""前端独立插件 Settings 表单行为测试：委托 Node.js 跑 plugin_settings_behavior.cjs。"""

from __future__ import annotations

import shutil
import subprocess
from pathlib import Path

import pytest

SCRIPT = Path(__file__).with_name("plugin_settings_behavior.cjs")


def test_plugin_settings_frontend_validation_behavior() -> None:
    """运行 Node 假 DOM 行为测试，核验数字/整数/邮箱/URL/正则与密钥安全清空。"""
    node = shutil.which("node")
    if node is None:
        pytest.skip("此行为测试需要 Node.js")
    result = subprocess.run([node, str(SCRIPT)], capture_output=True, text=True, timeout=30, check=False)
    assert result.returncode == 0, result.stdout + result.stderr
    assert "plugin_settings_behavior: ok" in result.stdout
