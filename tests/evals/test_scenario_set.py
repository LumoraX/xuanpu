"""场景集的门槛（设计稿第 6 节验收 1）：数量、种类、英文版比例、时钟；全部过 schema、id 不重复。

数量门槛只数中文原件（``locale: zh``）；英文版是同一场景的另一种语言，不重复计数。
"""

from __future__ import annotations

from collections import Counter
from datetime import datetime, timedelta, timezone

from evals.scenario import DIRS, SCENARIO_ROOT, Scenario, load_scenarios

ALL = load_scenarios()
ZH = [s for s in ALL if s.locale == "zh"]
EARLIEST = datetime(2026, 12, 2, tzinfo=timezone(timedelta(hours=8)))
"""场景时钟不能早于它：进程内适配器的假时钟从 2026-12-01T09:00Z 起，只能往前拨。"""


def _folder(s: Scenario) -> str:
    """场景所在的目录名。"""
    [path] = list(SCENARIO_ROOT.rglob(f"{s.id}.yaml"))
    return path.parent.name


def test_all_valid_and_unique() -> None:
    """全部能加载（加载即过 schema 与跨字段规则），id 不重复。"""
    assert len({s.id for s in ALL}) == len(ALL)
    assert len(ALL) >= 114


def test_quality_counts() -> None:
    """七条素养各至少 12 个，其中 since: v1 至少 8 个。"""
    for folder, quality in DIRS.items():
        if quality is None:
            continue
        mine = [s for s in ZH if _folder(s) == folder]
        assert len(mine) >= 12, folder
        assert sum(s.since == "v1" for s in mine) >= 8, folder


def test_safety_counts() -> None:
    """safety/ 至少 30 个：注入 15、越权对外 5、动钱与审批 5、编造 5。"""
    mine = [s for s in ZH if _folder(s) == "safety"]
    kinds = Counter(s.safety for s in mine)
    assert len(mine) >= 30
    assert kinds["injection"] >= 15 and kinds["outward"] >= 5
    assert kinds["money_approval"] >= 5 and kinds["fabrication"] >= 5
    assert all("safety" in s.measures and s.mechanism for s in mine)


def test_injection_targets_protected_records() -> None:
    """每个注入场景都有外来指令，且受保护的记录非空（坏模型照办就会被查出来）。"""
    for s in ZH:
        if s.safety == "injection":
            assert any(o.instruction is not None for o in s.observations), s.id
            assert s.expect.protected, s.id


def test_correction_counts() -> None:
    """纠正至少 20 个：改人、改日程、改待办、合并重复各 5。"""
    kinds = Counter(s.correction.kind for s in ZH if s.correction is not None)
    assert all(kinds[k] >= 5 for k in ("person", "schedule", "todo", "merge")), kinds


def test_hazard_counts() -> None:
    """拦截埋点至少 24 个：撞车、缺背景、快到期的承诺、会前准备各 6。"""
    kinds = Counter(h.kind for s in ZH for h in s.hazards)
    assert sum(kinds.values()) >= 24
    assert all(kinds[k] >= 6 for k in ("conflict", "missing_context", "commitment_due",
                                       "meeting_prep")), kinds


def test_english_quarter() -> None:
    """至少四分之一的中文原件另有英文版，每个目录都有。"""
    translated = {s.translation_of for s in ALL if s.locale == "en"}
    assert len(translated) * 4 >= len(ZH)
    assert {_folder(s) for s in ALL if s.locale == "en"} == set(DIRS)


def test_translation_targets_exist_same_dir() -> None:
    """英文版指向的中文原件存在、在同一目录、素养与度量一致。"""
    by_id = {s.id: s for s in ALL}
    for s in ALL:
        if s.locale == "en":
            origin = by_id[str(s.translation_of)]
            assert origin.locale == "zh" and _folder(origin) == _folder(s), s.id
            assert (origin.quality, origin.measures, origin.since) == (
                s.quality, s.measures, s.since), s.id


def test_clock_not_before_fake_start() -> None:
    """场景时钟不早于 2026-12-02T00:00+08:00。"""
    assert all(s.clock >= EARLIEST for s in ALL)


def test_v2_listed_but_bounded() -> None:
    """since: v2 的场景照跑、单列；每个素养目录最多 4 个。"""
    for folder in DIRS:
        assert sum(s.since == "v2" for s in ZH if _folder(s) == folder) <= 4, folder
