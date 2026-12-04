"""第二版查证卡与会诊卡：在 Node 里跑待核实徽标、出处安全写法、记成已证实、不用盯了、分歧预填、一致折叠、打开成果、事件重取与中英文的真脚本行为测试。"""

from __future__ import annotations

import shutil
import subprocess
from pathlib import Path

import pytest


@pytest.mark.parametrize("name", ["findings"])
def test_v2_behavior(name: str) -> None:
    """验收 14（查证卡）、15（会诊卡）。"""
    node = shutil.which("node")
    if node is None:
        pytest.skip("此脚本行为测试需要 Node.js；静态测试不需要")
    result = subprocess.run(
        [node, str(Path(__file__).with_name(f"{name}_behavior.cjs"))],
        capture_output=True, text=True, timeout=120, check=False,
    )
    assert result.returncode == 0, result.stdout + result.stderr
    assert f"{name} behavior passed" in result.stdout, result.stdout + result.stderr
