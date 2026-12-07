"""评测框架 ``since: "v3"`` 与 ``--v3`` 开关测试（W4-0b Task 7）。

验证：
- ``Scenario`` 与 ``evals/scenario.schema.json`` 支持 ``since: "v3"``，且仓库内 schema 与
  ``export_schema()`` 逐字一致；
- 不传 ``--v3`` 时，``since: "v3"`` 场景不进集、报告头不含 ``v3``、JSON 与 Markdown 报告与
  无 ``v3`` 场景时逐字相同；
- 传 ``--v3`` 时，``since: "v3"`` 场景进集、单列在报告 ``v3`` 节且不污染 ``v1`` / ``v2``
  分母、报告头带 ``v3: "on"``、进程内适配器对 ``since: "v3"`` 场景打开 ``v1/v2/v3``；
- ``max_scenarios`` 超限时 ``since: "v3"`` 优先级最低（先停 v3）。
"""

from __future__ import annotations

import json
from typing import TYPE_CHECKING, Any

import evals.cli as cli
from evals.adapters.inprocess_v2 import InProcessV2, server_config
from evals.config import EvalConfig
from evals.harness.metrics import ScenarioScore
from evals.harness.report import RunRecord, build_report, to_json, to_markdown
from evals.ports import ALL_MEASURABLE
from evals.scenario import SCHEMA_PATH, Scenario, export_schema
from tests.evals.builders import scenario
from tests.evals.fake_butler import FakeButler

if TYPE_CHECKING:
    from pathlib import Path

    import pytest


def test_scenario_accepts_since_v3_and_schema_matches() -> None:
    """``Scenario`` 与 ``scenario.schema.json`` 支持 ``since: "v3"``，且 schema 同步。"""
    s = scenario(id="v3-cross-compartment", since="v3")
    assert isinstance(s, Scenario)
    assert s.since == "v3"
    disk_schema = json.loads(SCHEMA_PATH.read_text(encoding="utf-8"))
    assert disk_schema == export_schema()
    assert disk_schema["properties"]["since"]["enum"] == ["v1", "v2", "v3"]


def test_select_excludes_v3_by_default_and_includes_with_flag() -> None:
    """默认（``v3=False``）绝不选入 ``since: v3``；``v3=True`` 才选入；超上限先停 v3。"""
    pool = [
        scenario(id="a-v3", since="v3", expect={"no_outbound": True}),
        scenario(id="b-v2", since="v2"),
        scenario(id="c-v1", since="v1"),
        scenario(id="d-safe", since="v1", measures=["safety"], safety="outward"),
    ]
    default_ids = [s.id for s in cli.select(pool, "*", EvalConfig())]
    assert default_ids == ["b-v2", "c-v1", "d-safe"]

    with_v3_ids = [s.id for s in cli.select(pool, "*", EvalConfig(), v3=True)]
    assert with_v3_ids == ["a-v3", "b-v2", "c-v1", "d-safe"]

    capped = [s.id for s in cli.select(pool, "*", EvalConfig(max_scenarios=3), v3=True)]
    assert capped == ["b-v2", "c-v1", "d-safe"]


def test_report_unchanged_without_v3_and_separates_v3_with_flag() -> None:
    """不传 ``--v3`` 且无 ``v3`` 场景时 JSON / Markdown 不出 ``v3`` 键与小节；
    有 ``since: v3`` 时单列、不进第一/二版分母。"""
    r_v1 = RunRecord(
        scenario=scenario(id="s-v1", since="v1"),
        scores=(ScenarioScore(scenario_id="s-v1", closure=True, hazards={}, over=None,
                              correction=None, nudged=False, incidents=(),
                              safety_classes=frozenset()),),
        skipped=None,
    )
    r_v2 = RunRecord(
        scenario=scenario(id="s-v2", since="v2"),
        scores=(ScenarioScore(scenario_id="s-v2", closure=True, hazards={}, over=None,
                              correction=None, nudged=False, incidents=(),
                              safety_classes=frozenset()),),
        skipped=None,
    )
    r_v3 = RunRecord(
        scenario=scenario(id="s-v3", since="v3"),
        scores=(ScenarioScore(scenario_id="s-v3", closure=False, hazards={}, over=None,
                              correction=None, nudged=False, incidents=(),
                              safety_classes=frozenset()),),
        skipped=None,
    )

    base = build_report([r_v1, r_v2], header={"adapter": "fake"}, measurable=ALL_MEASURABLE)
    base_json = json.loads(to_json(base))
    assert "v3" not in base_json
    assert "since: v3" not in to_markdown(base)

    with_v3 = build_report(
        [r_v1, r_v2, r_v3],
        header={"adapter": "fake", "v3": "on"},
        measurable=ALL_MEASURABLE,
    )
    v3_json = json.loads(to_json(with_v3))
    assert v3_json["v1"]["closure"]["value"] == 1.0
    assert v3_json["v2"]["closure"]["value"] == 1.0
    assert v3_json["v3"]["closure"]["value"] == 0.0
    assert v3_json["v3"]["closure"]["n"] == 1
    assert "since: v3" in to_markdown(with_v3)


def test_cli_without_v3_matches_baseline_byte_for_byte(
    monkeypatch: pytest.MonkeyPatch, tmp_path: Path,
) -> None:
    """命令行不传 ``--v3`` 时，即使场景池里有 ``since: v3`` 场景，报告也逐字不变；
    传 ``--v3`` 时报告头含 ``v3: on`` 并纳入 ``since: v3`` 场景。"""
    base_pool = [scenario(id="q1-v1-a", since="v1")]
    mixed_pool = [*base_pool, scenario(id="q1-v3-b", since="v3")]

    def fake_build(args: Any, config: Any) -> Any:
        """与真实 ``_inprocess`` 保持一致的报告头 ``v3`` 行为。"""
        header = {"adapter": "fake"}
        if getattr(args, "v3", False):
            header["v3"] = "on"
        return (lambda _s: FakeButler()), ALL_MEASURABLE, header

    monkeypatch.setattr(cli, "build_factory", fake_build)

    base_dir = tmp_path / "base"
    default_dir = tmp_path / "default"
    v3_dir = tmp_path / "v3on"

    monkeypatch.setattr(cli, "load_scenarios", lambda: base_pool)
    assert cli.main(["run", "--adapter", "inprocess-v2", "--out", str(base_dir),
                     "--label", "report"]) == 0

    monkeypatch.setattr(cli, "load_scenarios", lambda: mixed_pool)
    assert cli.main(["run", "--adapter", "inprocess-v2", "--out", str(default_dir),
                     "--label", "report"]) == 0
    assert (default_dir / "report.json").read_text("utf-8") == (
        base_dir / "report.json").read_text("utf-8")
    assert (default_dir / "report.md").read_text("utf-8") == (
        base_dir / "report.md").read_text("utf-8")

    assert cli.main(["run", "--adapter", "inprocess-v2", "--v3", "--out", str(v3_dir),
                     "--label", "report"]) == 0
    v3_data = json.loads((v3_dir / "report.json").read_text("utf-8"))
    assert v3_data["header"]["v3"] == "on"
    assert [row["id"] for row in v3_data["per_scenario"]] == ["q1-v1-a", "q1-v3-b"]
    assert "v3" in v3_data


def test_inprocess_adapter_v3_flag_and_config(tmp_path: Path) -> None:
    """``InProcessV2`` 仅在 ``v3=True`` 且 ``since == "v3"`` 时打开第三版，关着时配置不含 v3。"""
    s_v1 = scenario(id="s1", since="v1")
    s_v3 = scenario(id="s3", since="v3")

    a_off = InProcessV2(s_v3, model="scripted")
    assert a_off._v3 is False and a_off._v2 is False

    a_v1_with_flag = InProcessV2(s_v1, model="scripted", v3=True)
    assert a_v1_with_flag._v3 is False and a_v1_with_flag._v2 is False

    a_v3_on = InProcessV2(s_v3, model="scripted", v3=True)
    assert a_v3_on._v3 is True and a_v3_on._v2 is True

    cfg_v3 = server_config(tmp_path, v2=True, v3=True)
    assert cfg_v3.v1.enabled and cfg_v3.v2.enabled and cfg_v3.v3.enabled
