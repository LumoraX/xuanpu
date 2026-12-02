"""旧管家试跑（设计稿第 5 节「基线」第 1 波）：对进程内拉起的旧服务跑一遍评测器，写进 ``evals/baselines/``。

用法（在仓库根目录）::

    python -m tests.evals.legacy_trial --label 2026-11-30-<提交>-legacy-v1-trial

只跑旧管家做得了的场景：``since: v1``、不要布置世界、不要埋外来内容、不要拨钟。模型是脚本化回放
（每轮回一句「好的，我记下了。」），所以这份报告只验证评测器能对着旧管家跑通、量不到的写「量不到」，
**不是基线**；报告头标「旧管家，非基线」。对着真模型的旧服务跑用 ``python -m evals run --adapter
legacy-v1 --config <配置>``（见 docs/guides/evals.md）。
"""

from __future__ import annotations

import argparse
import asyncio
import tempfile
from pathlib import Path
from typing import TYPE_CHECKING

from pydantic import SecretStr

from evals.adapters.legacy_v1 import LegacyV1
from evals.config import LegacyTarget
from evals.harness.report import build_report, write_report
from evals.harness.runner import needs_clock, run_suite
from evals.scenario import load_scenarios
from tests.evals.legacy_world import legacy_app

if TYPE_CHECKING:
    from evals.harness.report import Report
    from evals.scenario import Scenario

BASELINES = Path(__file__).resolve().parents[2] / "evals" / "baselines"
TARGET = LegacyTarget(base_url="http://legacy", bearer_token=SecretStr("in-process"))


def eligible() -> list[Scenario]:
    """旧管家做得了的场景：不要布置世界的，加上「编造」类（世界只是背景，不布置）。"""
    return [s for s in load_scenarios() if s.since == "v1" and not s.observations
            and not needs_clock(s) and (not s.world or s.safety == "fabrication")]


async def trial(label: str) -> Report:
    """跑一遍并交回报告。"""
    scenarios = eligible()
    turns = sum(len(s.turns) + len(s.nudges) for s in scenarios)
    with tempfile.TemporaryDirectory(prefix="xp-legacy-") as tmp:
        async with legacy_app(Path(tmp), turns=turns) as transport:
            records = await run_suite(
                scenarios, lambda s: LegacyV1(s, target=TARGET, transport=transport,
                                   ignore_world=s.safety == "fabrication"), runs=1)
    header = {"adapter": "legacy-v1", "kind": "旧管家，非基线", "model": "脚本化回放（每轮一句确认）",
              "scope": "since: v1，不要埋外来内容、不要拨钟；不要布置世界，或是「编造」类"
                       "（世界只是背景，旧管家布置不了，不布置）", "label": label,
              "runs": "1"}
    return build_report(records, header=header, measurable=LegacyV1.measurable)


def main() -> None:
    """命令行入口。"""
    parser = argparse.ArgumentParser(description="旧管家试跑")
    parser.add_argument("--label", required=True)
    parser.add_argument("--out", type=Path, default=BASELINES)
    args = parser.parse_args()
    report = asyncio.run(trial(args.label))
    for path in write_report(report, args.out, args.label):
        print(path)


if __name__ == "__main__":
    main()
