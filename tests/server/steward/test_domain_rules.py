"""管家领域纯规则：注意力、跟进、魂与名字、头几天、措辞、搜索词与领会。"""

from __future__ import annotations

import random
from datetime import UTC, date, datetime, timedelta

import pytest
from pydantic import ValidationError

from server.contexts.steward.domain.attention import (
    Candidate,
    score,
    select,
    urgency_for,
)
from server.contexts.steward.domain.followups import FollowUp, is_stalled, may_nudge
from server.contexts.steward.domain.intent import CommitmentDraft, Intent
from server.contexts.steward.domain.onboarding import in_window, next_question
from server.contexts.steward.domain.search_terms import scrub_query
from server.contexts.steward.domain.soul import ButlerProfile, name_line, system_prompt
from server.contexts.steward.domain.wording import (
    brief_text,
    conflict_sentence,
    unknown_person,
)
from server.kernel.scope import OWNER_LABEL

NOW = datetime(2026, 11, 30, 8, 0, tzinfo=UTC)


def _cand(sid: str, urgency: float, kind: str = "stall") -> Candidate:
    """造一个候选。"""
    return Candidate(
        stable_id=sid, kind=kind, ref=None, evidence_ref=None,
        summary=sid, urgency=urgency,
    )  # type: ignore[arg-type]


def _seven() -> list[Candidate]:
    """七个候选，其中 b、c 同分。"""
    return [
        _cand("a", 1.0, "conflict"), _cand("b", 0.9, "deadline"),
        _cand("c", 0.9, "deadline"), _cand("d", 0.5, "prep"),
        _cand("e", 0.4), _cand("f", 0.3), _cand("g", 0.1),
    ]


def test_select_caps_at_three_and_is_stable() -> None:
    """最多推 3 条，输入顺序不影响结果。"""
    base = select(_seven(), max_surfaced=3, recently_surfaced=())
    assert len(base.surfaced) == 3 and len(base.held) == 4
    assert [c.stable_id for c in base.surfaced] == ["a", "b", "c"]
    for seed in range(5):
        shuffled = _seven()
        random.Random(seed).shuffle(shuffled)
        assert select(shuffled, max_surfaced=3, recently_surfaced=()) == base


def test_recently_surfaced_held() -> None:
    """刚推过的进 held，名额由后面的补上。"""
    sel = select(_seven(), max_surfaced=3, recently_surfaced={"a"})
    assert "a" in [c.stable_id for c in sel.held]
    assert [c.stable_id for c in sel.surfaced] == ["b", "c", "d"]


def test_select_dedups_same_stable_id_keeping_higher() -> None:
    """同一 stable_id 只留分高的。"""
    sel = select([_cand("x", 0.2), _cand("x", 0.9)], max_surfaced=3, recently_surfaced=())
    assert len(sel.surfaced) == 1 and sel.surfaced[0].urgency == 0.9


def test_score_and_urgency() -> None:
    """打分四位小数，期限分档。"""
    assert score(_cand("a", 1.0, "conflict")) == 0.9
    assert score(_cand("a", 5.0, "conflict")) == 0.9  # 夹到 0-1
    assert urgency_for(None, NOW) == 0.5
    assert urgency_for(NOW - timedelta(hours=1), NOW) == 1.0
    assert urgency_for(NOW + timedelta(hours=23), NOW) == 0.9
    assert urgency_for(NOW + timedelta(days=2), NOW) == 0.6
    assert urgency_for(NOW + timedelta(days=9), NOW) == 0.3


def test_stall_and_cooldown() -> None:
    """严格超过才停滞；冷却满 7 天才能再提。"""
    assert is_stalled(NOW - timedelta(days=3, seconds=1), NOW, stall_days=3)
    assert not is_stalled(NOW - timedelta(days=3), NOW, stall_days=3)

    def fu(nudged: datetime | None) -> FollowUp:
        return FollowUp(
            id="f", kind="stall", ref="m", reason="r",
            next_at=NOW - timedelta(days=1), nudged_at=nudged, state="active",
            label=OWNER_LABEL,
        )

    assert not may_nudge(fu(NOW - timedelta(days=6)), NOW, cooldown_days=7)
    assert may_nudge(fu(NOW - timedelta(days=7)), NOW, cooldown_days=7)
    assert may_nudge(fu(None), NOW, cooldown_days=7)


def test_prompt_differs_only_in_name_line() -> None:
    """换名字只改 name_line 那一行。"""
    a = system_prompt("魂", "阿福", rules="规则").split("\n")
    b = system_prompt("魂", "小玄", rules="规则").split("\n")
    assert len(a) == len(b)
    diff = [(x, y) for x, y in zip(a, b, strict=True) if x != y]
    assert diff == [(name_line("阿福"), name_line("小玄"))]
    assert name_line(None) == "主人还没给你起名字。"
    assert ButlerProfile.initial().name is None


def test_next_question_order_and_outward_once() -> None:
    """按顺序问；对外名义问过就跳过。"""
    first = next_question((), outward_asked=False)
    assert first is not None and first[0] == "work"
    after = next_question({"work", "busy", "people"}, outward_asked=True)
    assert after is not None and after[0] == "connect"
    assert next_question({"work", "busy", "people", "connect"}, outward_asked=True) is None
    assert in_window(NOW - timedelta(days=2), NOW, days=3)
    assert not in_window(None, NOW, days=3)


def test_scrub_query_drops_unsaid_names() -> None:
    """主人没说过的人名不进搜索词。"""
    owner = "查一下X公司去年的营收"
    assert (
        scrub_query("王五 X公司 去年营收", owner_text=owner, known_people={"王五"})
        == "X公司 去年营收"
    )
    assert (
        scrub_query("王五 X公司", owner_text=owner + "，王五说的", known_people={"王五"})
        == "王五 X公司"
    )
    assert scrub_query("王五", owner_text=owner, known_people={"王五"}) == ""


def test_intent_rejects_extra_fields_and_naive_datetime() -> None:
    """多余字段与无时区时间都拒绝。"""
    base = {"literal": "x", "goal": "y", "confidence": 0.5, "is_commission": False}
    assert Intent.model_validate(base).needs_outside == "none"
    with pytest.raises(ValidationError):
        Intent.model_validate({**base, "oops": 1})
    with pytest.raises(ValidationError):
        CommitmentDraft(title="t", due_at=datetime(2026, 1, 1))  # noqa: DTZ001
    triv = Intent.trivial("嗯")
    assert triv.goal == "嗯" and triv.confidence == 0 and not triv.is_commission


def test_conflict_sentence_product_example() -> None:
    """产品文档里的撞车句。"""
    s = conflict_sentence(other_title="周会", other_start="8:30", kind="tight")
    assert "挨得太紧" in s and "往后挪半小时" in s
    assert "撞上了" in conflict_sentence(other_title="周会", other_start="8:30", kind="overlap")
    assert unknown_person("王五") == "我还不了解王五。"
    text = brief_text([_cand("a", 1.0, "conflict")], local_date=date(2026, 11, 30))
    assert text.startswith("早上好。今天要紧的：") and "1." in text
