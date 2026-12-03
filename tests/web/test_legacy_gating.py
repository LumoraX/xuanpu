"""旧入口藏起 L14 关掉的死路：真实旧脚本在 Node 里跑，默认配置下入口不出现，服务端放行时出现。"""

from __future__ import annotations

import shutil
import subprocess
from pathlib import Path

import pytest

from web import static_dir


def test_legacy_entries_follow_server_gates() -> None:
    """能力市场、发布与回退、干净卸载、跨节点诊断：404/403 或身份不够时不出现，放行时出现。"""
    node = shutil.which("node")
    if node is None:
        pytest.skip("此脚本行为测试需要 Node.js；静态测试不需要")
    result = subprocess.run(
        [node, str(Path(__file__).with_name("legacy_gating_behavior.cjs")), str(static_dir())],
        capture_output=True, text=True, timeout=30, check=False,
    )
    assert result.returncode == 0, result.stdout + result.stderr
    assert "legacy gating behavior passed" in result.stdout, result.stdout + result.stderr


def test_console_marketplace_tab_is_feature_gated() -> None:
    """完整工作台的能力市场页签标了要探测的能力，不只靠管理员身份出现。"""
    html = (static_dir() / "index.html").read_text(encoding="utf-8")
    assert 'data-tab="marketplace" data-feature="marketplace"' in html
