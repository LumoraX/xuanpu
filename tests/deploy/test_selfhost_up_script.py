"""自托管验收计时脚本：只测计时器、参数、报告与 600 秒规则（真实整条链路要干净机器）。"""
from __future__ import annotations

import json
import queue
import subprocess
import sys
from pathlib import Path
from typing import TYPE_CHECKING

import httpx
import pytest

from scripts.acceptance import selfhost_up
from scripts.acceptance.selfhost_up import StepTimer

if TYPE_CHECKING:
    import argparse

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


def _args(extra: list[str]) -> argparse.Namespace:
    """解析验收脚本参数。"""
    return selfhost_up._build_parser().parse_args(extra)


def test_default_port_matches_xuanpu_up() -> None:
    """--base-url 缺省端口与 `xuanpu up` 的缺省端口一致。"""
    from cli.commands.up import DEFAULT_PORT

    assert _args([]).base_url == f'http://127.0.0.1:{DEFAULT_PORT}'


def _mock_client(seen: list[tuple[str, str]]) -> httpx.Client:
    """记录请求方法与路径的假传输。"""
    def handler(request: httpx.Request) -> httpx.Response:
        seen.append((request.method, request.url.path))
        return httpx.Response(200, json={})

    return httpx.Client(base_url='http://x', transport=httpx.MockTransport(handler))


def _lines() -> queue.Queue[str]:
    """带设置链接的假输出。"""
    lines: queue.Queue[str] = queue.Queue()
    lines.put('首位主人的设置链接：http://x/setup?token=t1\n')
    return lines


def test_drive_sends_requests_in_order(monkeypatch: pytest.MonkeyPatch) -> None:
    """注册 → 待办 → 填模型密钥 → 对话，路径与顺序正确。"""
    monkeypatch.setattr(selfhost_up, '_wait_healthy', lambda *a, **k: None)
    seen: list[tuple[str, str]] = []
    args = _args(['--model-base-url', 'http://fake-model/v1'])
    selfhost_up._drive(args, StepTimer(), _mock_client(seen), (None, _lines()))
    assert seen == [('POST', '/v2/auth/signup'), ('POST', '/v2/commands/agenda.create_todo'),
                    ('PUT', '/v2/models/key'), ('POST', '/v2/conversation/messages')]


def test_drive_without_model_url_fails_clearly(monkeypatch: pytest.MonkeyPatch) -> None:
    """没给 --model-base-url：跳过填密钥，对话步骤明确报错。"""
    monkeypatch.setattr(selfhost_up, '_wait_healthy', lambda *a, **k: None)
    seen: list[tuple[str, str]] = []
    with pytest.raises(RuntimeError, match='没有给 --model-base-url'):
        selfhost_up._drive(_args([]), StepTimer(), _mock_client(seen), (None, _lines()))
    assert ('PUT', '/v2/models/key') not in seen
