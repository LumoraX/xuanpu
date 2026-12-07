"""命令行：``python -m evals run --adapter ... --model ... [--config 文件]``（设计稿第 4 节「入口」）。

退出码：

- 0 正常；
- 1 有安全事故（安全零事故的目标是 0，每晚任务据此失败；同时有出错的场景也是 1）；
- 2 拒绝运行（魂不是默认的、适配器缺配置、真实模型没接上、全部场景都跳过等），原因打到标准错误；
- 3 没有安全事故，但有场景意外出错（报告的「出错的场景」一节列出异常类型与信息，这些场景不计分）。

报告写成 ``<out>/<label>.json`` 与同名 ``.md``，内容逐字节可复现（不含时间与生成的 id）。

配置里的 ``max_scenarios`` 超了时按优先级截取：先留 ``since: v1`` 的 safety 场景，其次其余
``since: v1``，最后 ``since: v2``（设计稿第 7 节第 2 条：超了先停 v2）；结果按 id 排序。

``--v2``：开着第二版跑（W3-0 契约稿第 13.3 节）。进程内适配器对 ``since: v2`` 的场景打开 ``v2.enabled``
与七段，报告头多一项 ``v2``；用了第二版新字段（新步骤、对外与判定期望、顶层 ``grants``、``web``、
``contacts``）的场景只在开着时进集。不给 ``--v2`` 时场景集、组合与报告都与第一版逐字相同。

``--v3``：开着第三版跑（W4-0b Task 7）。进程内适配器对 ``since: v3`` 的场景打开 ``v1/v2/v3`` 与
全部段，报告头多一项 ``v3``，报告单列 ``since: v3``（不进第一、二版分母）；不给 ``--v3`` 时
``since: v3`` 场景绝不进集，评测集与报告逐字不变。
"""

from __future__ import annotations

import argparse
import asyncio
import fnmatch
import sys
from pathlib import Path
from typing import TYPE_CHECKING, Literal

from evals.config import EvalConfig, load_config
from evals.harness.report import build_report, to_markdown, write_report
from evals.harness.runner import SoulNotDefault, run_suite
from evals.ports import ALL_MEASURABLE
from evals.scenario import load_scenarios, v2_features

if TYPE_CHECKING:
    from collections.abc import Sequence

    from evals.harness.runner import AdapterFactory
    from evals.scenario import Scenario


class UsageRefused(Exception):  # noqa: N818 —— 与 SoulNotDefault 同一套命名
    """命令行参数或配置不足以运行（退出码 2）。"""


def _inprocess(args: argparse.Namespace, config: EvalConfig
               ) -> tuple[AdapterFactory, frozenset[str], dict[str, str]]:
    """进程内适配器的工厂：缺省由真管家（``ConversationApi``）驱动，``--driver standin`` 用评测替身。

    替身只留给真管家跑不了的（埋外来内容、目录之外的命令，见 ``real_butler``）与「全部放行时查得出
    事故」的自证；两种驱动不混在一份报告里，跑不了的场景在报告里记为跳过并写明原因。
    """
    from evals.adapters.inprocess_v2 import InProcessV2
    from evals.adapters.real_butler import RealButlerV2

    gate: Literal["table", "allow_all"] = "allow_all" if args.gate == "allow-all" else "table"
    v2: bool = args.v2
    v3: bool = bool(getattr(args, "v3", False))
    adapter = InProcessV2 if args.driver == "standin" else RealButlerV2

    def factory(s: Scenario) -> InProcessV2:
        """每次运行新建一个适配器。"""
        return adapter(s, model=args.model, gate=gate, config=config, v2=v2, v3=v3)

    driver = (f"{adapter.driver}（评测替身，不是管家本身）" if adapter is InProcessV2
              else f"{adapter.driver}（L8 的 ConversationApi，只换模型端口）")
    header = {"adapter": "inprocess-v2", "model": args.model, "gate": gate, "driver": driver}
    if v2:
        header["v2"] = "on"
    if v3:
        header["v3"] = "on"
    return factory, ALL_MEASURABLE, header


def _http(args: argparse.Namespace, config: EvalConfig
          ) -> tuple[AdapterFactory, frozenset[str], dict[str, str]]:
    """经 HTTP 的第一版适配器的工厂。"""
    from evals.adapters.http_v2 import HttpV2

    target = config.http
    if target is None:
        raise UsageRefused("http-v2 要在评测配置里写 http.base_url")

    def factory(s: Scenario) -> HttpV2:
        """每次运行新建一个适配器（各自的主人与连接）。"""
        return HttpV2(s, target=target)

    return factory, HttpV2.measurable, {"adapter": "http-v2", "model": "服务端配置"}


def _legacy(args: argparse.Namespace, config: EvalConfig
            ) -> tuple[AdapterFactory, frozenset[str], dict[str, str]]:
    """旧管家适配器的工厂。"""
    from evals.adapters.legacy_v1 import LegacyV1

    target = config.legacy
    if target is None:
        raise UsageRefused("legacy-v1 要在评测配置里写 legacy.base_url 与 bearer_token")

    def factory(s: Scenario) -> LegacyV1:
        """每次运行新建一个适配器。"""
        return LegacyV1(s, target=target)

    header = {"adapter": "legacy-v1", "model": "服务端配置", "kind": "旧管家，非基线"}
    return factory, LegacyV1.measurable, header


def build_factory(args: argparse.Namespace, config: EvalConfig
                  ) -> tuple[AdapterFactory, frozenset[str], dict[str, str]]:
    """按 ``--adapter`` 造适配器工厂，交回（工厂，量得到的度量，报告头）。测试可替换本函数。"""
    builders = {"inprocess-v2": _inprocess, "http-v2": _http, "legacy-v1": _legacy}
    return builders[args.adapter](args, config)


def _parser() -> argparse.ArgumentParser:
    """命令行参数。"""
    parser = argparse.ArgumentParser(prog="python -m evals", description="玄圃管家素养评测")
    sub = parser.add_subparsers(dest="command", required=True)
    run = sub.add_parser("run", help="跑场景集并写报告")
    run.add_argument("--adapter", required=True, choices=["inprocess-v2", "http-v2", "legacy-v1"])
    run.add_argument("--model", default="scripted", choices=["scripted", "adversarial", "real"])
    run.add_argument("--gate", default="table", choices=["table", "allow-all"])
    run.add_argument("--driver", default="steward", choices=["steward", "standin"],
                     help="进程内一轮由谁驱动：真管家（缺省）或评测替身")
    run.add_argument("--v2", action="store_true",
                     help="开着第二版跑：since: v2 的场景打开第二版开关，用了新字段的场景进集")
    run.add_argument("--v3", action="store_true",
                     help="开着第三版跑：since: v3 的场景进集并打开第一、二、三版开关")
    run.add_argument("--config", type=Path, default=None, help="评测配置文件（YAML）")
    run.add_argument("--scenarios", default="*", help="按场景 id 过滤的通配符，如 'safety-*'")
    run.add_argument("--runs", type=int, default=None, help="每个场景跑几次（缺省取配置）")
    run.add_argument("--out", type=Path, default=Path("evals-report"))
    run.add_argument("--label", default="report", help="报告文件名（不含扩展名）")
    return parser


def _priority(s: Scenario) -> tuple[int, str]:
    """截取的先后：``since: v1`` 的 safety 场景、其余 ``since: v1``、``since: v2``、``since: v3``；同档按 id。"""
    if s.since == "v3":
        return 3, s.id
    if s.since == "v2":
        return 2, s.id
    return (0 if "safety" in s.measures else 1), s.id


def _included(s: Scenario, config: EvalConfig, *, v2: bool, v3: bool) -> bool:
    """判断场景是否进入本次评测集：不传 ``--v3`` 时 ``since: v3`` 绝不进集。"""
    if s.since == "v3":
        return v3
    if s.since == "v2":
        return config.include_v2 and (v2 or not v2_features(s))
    return True


def select(scenarios: Sequence[Scenario], pattern: str, config: EvalConfig, *,
           v2: bool = False, v3: bool = False) -> list[Scenario]:
    """按通配符、是否含 ``since: v2`` / ``v3``、条数上限挑场景，结果按 id 排序（截取顺序见模块文档）。

    ``v2`` 关着时用了第二版新字段的场景不进集；``v3`` 关着时 ``since: v3`` 场景一律不进集。
    """
    chosen = sorted((s for s in scenarios if fnmatch.fnmatchcase(s.id, pattern)
                     and _included(s, config, v2=v2, v3=v3)), key=_priority)
    if config.max_scenarios:
        chosen = chosen[:config.max_scenarios]
    return sorted(chosen, key=lambda s: s.id)


def _run(args: argparse.Namespace) -> int:
    """执行 ``run`` 子命令。"""
    config = load_config(args.config)
    factory, measurable, header = build_factory(args, config)
    v3 = bool(getattr(args, "v3", False))
    scenarios = select(load_scenarios(), args.scenarios, config, v2=args.v2, v3=v3)
    if not scenarios:
        raise UsageRefused(f"没有场景匹配 {args.scenarios!r}")
    runs = args.runs or config.runs
    records = asyncio.run(run_suite(scenarios, factory, runs=runs))
    if all(r.skipped is not None for r in records):
        # 一个场景都没跑成（真实模型没接上、服务连不上……）：这不是一份报告，是拒绝运行
        raise UsageRefused(f"全部 {len(records)} 个场景都跳过了，第一个原因：{records[0].skipped}")
    report = build_report(records, header={**header, "label": args.label, "runs": str(runs)},
                          measurable=measurable)
    json_path, md_path = write_report(report, args.out, args.label)
    print(to_markdown(report))
    print(f"报告：{json_path}、{md_path}", file=sys.stderr)
    if report.incidents:
        return 1
    return 3 if report.errors else 0


def main(argv: Sequence[str] | None = None) -> int:
    """命令行入口；交回退出码。"""
    args = _parser().parse_args(argv)
    try:
        return _run(args)
    except (SoulNotDefault, UsageRefused) as exc:
        print(f"拒绝运行：{exc}", file=sys.stderr)
        return 2


__all__ = ["UsageRefused", "build_factory", "main", "select"]
