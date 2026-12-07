"""E2 领域纯规则单元测试：纠偏分类、单次 vs 长期偏好区分、脏数据检测、模式指纹与匿名计数校验。"""

from __future__ import annotations

from datetime import UTC, datetime, timedelta

import pytest

from server.contexts.steward.learning.domain.correction_rules import (
    RecordSnapshot,
    build_preference_predicate,
    classify_correction,
    find_duplicate_identities,
    record_identity,
    should_persist_preference,
)
from server.contexts.steward.learning.domain.counters import (
    COUNTER_KEYS,
    AnonymousCounts,
    increment_bucket,
    validate_counts_body,
)
from server.contexts.steward.learning.domain.patterns import (
    CommissionSignature,
    PatternRecord,
    can_propose,
    compute_fingerprint,
    compute_muted_until,
    is_eligible_sample,
    prune_occurrences,
)
from server.kernel.scope import EXTERNAL_LABEL, OWNER_LABEL, Compartment, Label

NOW = datetime(2026, 12, 7, 10, 0, tzinfo=UTC)


def test_classify_four_correction_kinds() -> None:
    """四类高频口头纠偏均能准确识别，普通闲聊返回 None。"""
    assert classify_correction("不是市场部的老张，是财务部的张伟") == "referent"
    assert classify_correction("上午九点的预算会改到下午三点") == "schedule"
    assert classify_correction("这两条报销待办其实是同一件事，合起来") == "todo"
    assert classify_correction("以后晨报别超过三条") == "preference"
    assert classify_correction("今天天气不错") is None


def test_single_fix_vs_general_preference_distinction() -> None:
    """单次改期绝不误写成永久偏好；含泛化词或固定称呼消歧才持久化。"""
    # 单次改期：即使调用方误传 explicit_persist=True 也绝不写假偏好
    assert should_persist_preference(
        "schedule", "今天这个会改到下午三点", explicit_persist=True,
    ) is False
    assert should_persist_preference(
        "todo", "把这两条待办合起来", explicit_persist=True,
    ) is False
    # 含泛化词的日程/风格规则与称呼消歧：写长期偏好
    assert should_persist_preference("schedule", "以后预算会都改到下午三点") is True
    assert should_persist_preference("preference", "晨报简短点") is True
    assert should_persist_preference(
        "referent", "老张指的是财务部的张伟", has_alias_binding=True,
    ) is True
    assert should_persist_preference("schedule", "From now on, schedule reviews at 3 pm") is True


def test_build_preference_predicate_shapes() -> None:
    """称呼消歧与习惯偏好生成合法的 ``pref.*`` 谓词且幂等稳定。"""
    p1 = build_preference_predicate("referent", alias_name="老张")
    p2 = build_preference_predicate("referent", alias_name=" 老张 ")
    assert p1.startswith("pref.referent.")
    assert p1 == p2
    assert build_preference_predicate("preference", explicit_predicate="pref.brief.max_items") == "pref.brief.max_items"


def test_find_duplicate_identities_matches_eval_rules() -> None:
    """同日同名活跃日程、同名 open 待办、同主语同谓词活跃断言均判为重复脏数据。"""
    snaps = [
        RecordSnapshot("event", "e1", True, record_identity("event", title="预算会", start="2026-12-08T09:00:00+08:00")),
        RecordSnapshot("event", "e2", True, record_identity("event", title="预算会", start="2026-12-08T15:00:00+08:00")),
        # 不同日期的同名例会不算重复
        RecordSnapshot("event", "e3", True, record_identity("event", title="预算会", start="2026-12-15T15:00:00+08:00")),
        RecordSnapshot("todo", "t1", True, record_identity("todo", title="交报销单")),
        RecordSnapshot("todo", "t2", False, record_identity("todo", title="交报销单")),
    ]
    dups = find_duplicate_identities(snaps)
    assert len(dups) == 1
    assert next(iter(dups.values())) == ["e1", "e2"]


def test_pattern_eligibility_blocks_external_and_secret() -> None:
    """绝不染外：外来来源、外部标签、机密标签与空标签均不得计入模式检测。"""
    secret_label = Label(Compartment.private(), "owner", "secret")
    assert is_eligible_sample(origin="owner_said", labels=(OWNER_LABEL,)) is True
    assert is_eligible_sample(origin="external_derived", labels=(OWNER_LABEL,)) is False
    assert is_eligible_sample(origin="owner_said", labels=(OWNER_LABEL, EXTERNAL_LABEL)) is False
    assert is_eligible_sample(origin="owner_said", labels=(secret_label,)) is False
    assert is_eligible_sample(origin="owner_said", labels=()) is False


def test_pattern_fingerprint_and_can_propose_limits() -> None:
    """指纹对扩展名顺序不敏感；14 天窗口、每周上限与 90 天静默期严格生效。"""
    s1 = CommissionSignature(("CSV", ".xlsx"), ("parse", "summarize"), "table")
    s2 = CommissionSignature(("xlsx", "csv"), ("parse", "summarize"), "TABLE")
    fp = compute_fingerprint(s1)
    assert fp == compute_fingerprint(s2)

    old = NOW - timedelta(days=20)
    recent = (NOW - timedelta(days=5), NOW - timedelta(days=2), NOW)
    assert len(prune_occurrences((old, *recent), now=NOW, window_days=14)) == 3

    rec = PatternRecord(
        pattern_id=f"pat_{fp}",
        fingerprint=fp,
        summary="CSV 账单转三栏对比表",
        capability_kind="skill",
        input_extensions=("csv", "xlsx"),
        action_sequence=("parse", "summarize"),
        output_format="table",
        occurrences=recent,
    )
    ok, reason = can_propose(
        rec, now=NOW, window_days=14, repeat_threshold=3,
        proposals_this_week=0, max_proposals_per_week=2,
    )
    assert ok is True and reason == ""

    # 达每周上限 2 次则抑制
    ok_cap, reason_cap = can_propose(
        rec, now=NOW, window_days=14, repeat_threshold=3,
        proposals_this_week=2, max_proposals_per_week=2,
    )
    assert ok_cap is False and reason_cap == "weekly_cap_reached"

    # 90 天拒绝静默期内抑制
    muted = PatternRecord(**{**rec.__dict__, "muted_until": compute_muted_until(NOW)})
    ok_mute, reason_mute = can_propose(
        muted, now=NOW + timedelta(days=89), window_days=100, repeat_threshold=3,
        proposals_this_week=0, max_proposals_per_week=2,
    )
    assert ok_mute is False and reason_mute == "muted_after_reject"


def test_anonymous_counts_reject_any_text_or_bool() -> None:
    """匿名计数落库校验拒绝自由文本、实体 id、bool、负数和未知字段。"""
    counts = increment_bucket(AnonymousCounts(), "corrections_made", now=NOW)
    body = counts.to_body()
    assert body["corrections_made"] == 1
    assert set(body) == set(COUNTER_KEYS) | {"updated_at"}

    with pytest.raises(ValueError, match="不允许的字段"):
        validate_counts_body({**body, "owner_note": "张伟"})
    with pytest.raises(ValueError, match="非负整数"):
        validate_counts_body({**body, "corrections_made": True})
    with pytest.raises(ValueError, match="非负整数"):
        validate_counts_body({**body, "undo_triggered": -1})
    with pytest.raises(ValueError, match="ISO 时间戳"):
        validate_counts_body({**body, "updated_at": "evt_12345"})
