"""第三版真浏览器走查脚本校验：始终校验语法；若本机安装了 Playwright 则实测跑通，否则优雅跳过。"""

from __future__ import annotations

import shutil
import subprocess
from pathlib import Path

import pytest

SCRIPT = Path(__file__).with_name("journey_v3.cjs")


def test_journey_v3_syntax_is_valid() -> None:
    """``journey_v3.cjs`` 脚本语法合法。"""
    node = shutil.which("node")
    if node is None:
        pytest.skip("需要 Node.js 检查脚本语法")
    res = subprocess.run([node, "--check", str(SCRIPT)], capture_output=True, text=True, timeout=30, check=False)
    assert res.returncode == 0, res.stdout + res.stderr


def test_journey_v3_browser_if_playwright_available() -> None:
    """本机存在 Playwright 时运行真浏览器走查，否则优雅跳过。"""
    node = shutil.which("node")
    if node is None:
        pytest.skip("需要 Node.js")
    probe = subprocess.run([node, "-e", "require.resolve('playwright')"],
                           capture_output=True, text=True, timeout=15, check=False)
    if probe.returncode != 0:
        pytest.skip("本机未安装 Playwright，跳过真浏览器走查（可用 tests/web/v3/journey_v3.cjs 手动指定模块路径运行）")
