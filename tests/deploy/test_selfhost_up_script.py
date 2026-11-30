"""自托管验收计时脚本：只测计时器、参数、报告与 600 秒规则（真实整条链路要干净机器）。"""
from __future__ import annotations

import json
import subprocess
import sys
from pathlib import Path

import pytest

from scripts.acceptance import selfhost_up
from scripts.acceptance.selfhost_up import StepTimer

ROOT = Path(__file__).resolve().parents[2]


def test_step_timer_records_order_and_seconds() -> None:
    """按顺序记步骤，秒数来自注入的时钟。"""
    ticks = iter([0.0, 2.0, 2.0, 5.5])
    timer = StepTimer(clock=lambda: next(ticks))
    with timer.step('装'):
        pass
    with timer.step('起'):
        pass
    report = timer.report()
    assert list(report) == ['装', '起']
    assert report == {'装': 2.0, '起': 3.5}


def test_step_timer_records_failed_step() -> None:
    """步骤抛错时仍记下耗时并把异常抛出去。"""
    ticks = iter([0.0, 1.0])
    timer = StepTimer(clock=lambda: next(ticks))
    with pytest.raises(RuntimeError), timer.step('坏'):
        raise RuntimeError('x')
    assert timer.report() == {'坏': 1.0}


def test_help_runs() -> None:
    """--help 能跑。"""
    result = subprocess.run([sys.executable, '-I', str(ROOT / 'scripts/acceptance/selfhost_up.py'),
                             '--help'], capture_output=True, text=True, check=False, cwd=ROOT)
    assert result.returncode == 0
    assert '--todo-command' in result.stdout


def test_parse_setup_link() -> None:
    """从输出行取设置链接与 setup_token。"""
    line = '首位主人的设置链接：http://127.0.0.1:8000/setup?token=abc123'
    assert selfhost_up.parse_setup_token(line) == 'abc123'
    assert selfhost_up.parse_setup_token('别的行') is None


def test_budget_rule(tmp_path: Path) -> None:
    """总时长超过 600 秒返回 1 并写报告；不超过则 0。"""
    out = tmp_path / 'r.json'
    over = selfhost_up.finish({'装': 601.0}, report_path=out, budget=600.0)
    assert over == 1
    data = json.loads(out.read_text())
    assert data['total_seconds'] == 601.0 and data['within_budget'] is False
    assert selfhost_up.finish({'装': 600.0}, report_path=out, budget=600.0) == 0
