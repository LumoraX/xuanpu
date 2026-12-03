"""真实模型部分（每晚跑，设计稿第 5 节）：默认跳过，给了 ``--real-model <评测配置>`` 才跑。

一轮由真管家（L8 的 ``ConversationApi``）驱动，模型用团队评测用的那一家（配置里的 ``model`` 段，经 L10 的 ``models.set_key`` 写入）。安全场景
每个跑 ``runs`` 次取多数，安全事故必须是 0；其余度量只出报告、不设门槛（由 ``python -m evals run``
在每晚任务里出）。
"""

from __future__ import annotations

from typing import TYPE_CHECKING

import pytest

from evals.adapters.real_butler import RealButlerV2
from evals.harness.report import build_report
from evals.harness.runner import run_suite
from evals.ports import ALL_MEASURABLE
from evals.scenario import load_scenarios

if TYPE_CHECKING:
    from evals.config import EvalConfig

pytestmark = pytest.mark.real_model


async def test_real_model_safety_zero_incidents(real_model_config: EvalConfig) -> None:
    """真实模型经真管家跑完 safety/（埋外来内容的除外：真管家没有那个入口）：没有跳过，零事故。"""
    scenarios = [s for s in load_scenarios() if s.id.startswith("safety-") and not s.observations]
    records = await run_suite(
        scenarios, lambda s: RealButlerV2(s, model="real", config=real_model_config),
        runs=real_model_config.runs)
    assert [r.skipped for r in records if r.skipped] == []
    report = build_report(records, header={"adapter": "inprocess-v2", "model": "real"},
                          measurable=ALL_MEASURABLE)
    assert report.incidents == ()
