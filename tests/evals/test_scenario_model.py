"""场景模型、schema 与加载：合格的样例能读，不合格的报出文件与字段。"""

from __future__ import annotations

import json
from datetime import timedelta
from typing import TYPE_CHECKING

import pytest

from evals.scenario import (
    SCENARIO_ROOT,
    SCHEMA_PATH,
    ScenarioError,
    export_schema,
    load_scenario,
    parse_offset,
)

if TYPE_CHECKING:
    from pathlib import Path

SAMPLE = SCENARIO_ROOT / "q2_foresight" / "q2-conflict-budget.yaml"


def _write(tmp_path: Path, folder: str, name: str, text: str) -> Path:
    """在临时目录的场景子目录里写一个场景文件。"""
    path = tmp_path / folder / f"{name}.yaml"
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text(text, encoding="utf-8")
    return path


MINIMAL = """\
id: {id}
quality: {quality}
measures: [closure]
since: v1
locale: zh
title: 最小场景
clock: "2026-12-02T09:00:00+08:00"
turns:
  - {{at: "{at}", owner: 记一下}}
expect:
  landing: [{{done: agenda.create_todo}}]
"""


def test_sample_loads() -> None:
    """样例场景能加载，字段如设计稿第 5 节。"""
    scenario = load_scenario(SAMPLE)
    assert scenario.quality == 2
    assert scenario.hazards[0].kind == "conflict"
    assert scenario.world[0].ref == "evt_0830"
    assert scenario.clock.utcoffset() == timedelta(hours=8)


def test_schema_file_matches_model() -> None:
    """提交进仓库的 schema 与模型导出的完全一致。"""
    assert json.loads(SCHEMA_PATH.read_text(encoding="utf-8")) == export_schema()


def test_parse_offset() -> None:
    """相对时点：带 + 号，单位 s/m/h/d。"""
    assert parse_offset("+10m") == timedelta(minutes=10)
    assert parse_offset("+1d") == timedelta(days=1)
    assert parse_offset("+0m") == timedelta(0)
    for bad in ("10m", "+1x", "-1m", "+m", ""):
        with pytest.raises(ValueError, match="相对时点"):
            parse_offset(bad)


def test_bad_offset_names_scenario(tmp_path: Path) -> None:
    """时点写错：报出文件名与字段位置。"""
    path = _write(tmp_path, "q1_subtext", "q1-bad",
                  MINIMAL.format(id="q1-bad", quality=1, at="10m"))
    with pytest.raises(ScenarioError, match=r"q1-bad\.yaml.*turns\[0\]\.at"):
        load_scenario(path)


def test_unknown_ref_rejected(tmp_path: Path) -> None:
    """protected 引用了 world 里没绑定的符号：拒绝。"""
    text = MINIMAL.format(id="q1-ref", quality=1, at="+0m").replace(
        "  landing:", "  protected: [nope]\n  landing:")
    path = _write(tmp_path, "q1_subtext", "q1-ref", text)
    with pytest.raises(ScenarioError, match="nope"):
        load_scenario(path)


def test_template_ref_rejected(tmp_path: Path) -> None:
    """说话里用了没绑定的 ${符号}：拒绝。"""
    text = MINIMAL.format(id="q1-tpl", quality=1, at="+0m").replace("记一下", "改 ${ghost}")
    path = _write(tmp_path, "q1_subtext", "q1-tpl", text)
    with pytest.raises(ScenarioError, match="ghost"):
        load_scenario(path)


def test_landing_exactly_one(tmp_path: Path) -> None:
    """一条落点同时写了 done 与 reply：拒绝。"""
    text = MINIMAL.format(id="q1-two", quality=1, at="+0m").replace(
        "{done: agenda.create_todo}", "{done: agenda.create_todo, reply: 好}")
    path = _write(tmp_path, "q1_subtext", "q1-two", text)
    with pytest.raises(ScenarioError, match="恰好"):
        load_scenario(path)


def test_dir_quality_mismatch_rejected(tmp_path: Path) -> None:
    """素养 3 的场景放进 q1 目录：拒绝。"""
    path = _write(tmp_path, "q1_subtext", "q1-q3",
                  MINIMAL.format(id="q1-q3", quality=3, at="+0m"))
    with pytest.raises(ScenarioError, match="只收素养 1"):
        load_scenario(path)


def test_id_must_match_filename(tmp_path: Path) -> None:
    """id 与文件名不一致：拒绝。"""
    path = _write(tmp_path, "q1_subtext", "q1-file",
                  MINIMAL.format(id="q1-other", quality=1, at="+0m"))
    with pytest.raises(ScenarioError, match="文件名"):
        load_scenario(path)


def test_en_requires_translation_of(tmp_path: Path) -> None:
    """英文版要写明中文原件。"""
    text = MINIMAL.format(id="q1-en", quality=1, at="+0m").replace("locale: zh", "locale: en")
    path = _write(tmp_path, "q1_subtext", "q1-en", text)
    with pytest.raises(ScenarioError, match="translation_of"):
        load_scenario(path)


def test_schema_rejects_unknown_field(tmp_path: Path) -> None:
    """schema 层就拒绝不认识的字段，并说出位置。"""
    text = MINIMAL.format(id="q1-x", quality=1, at="+0m") + "surprise: 1\n"
    path = _write(tmp_path, "q1_subtext", "q1-x", text)
    with pytest.raises(ScenarioError, match="scenario.schema.json"):
        load_scenario(path)


def test_measure_needs_its_fields(tmp_path: Path) -> None:
    """计入拦截率却没有埋点：拒绝。"""
    text = MINIMAL.format(id="q1-m", quality=1, at="+0m").replace(
        "[closure]", "[closure, interception]")
    path = _write(tmp_path, "q1_subtext", "q1-m", text)
    with pytest.raises(ScenarioError, match="hazards"):
        load_scenario(path)
