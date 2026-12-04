"""长期授权领域纯函数的单测：状态机、范围校验、条件、复述、下一次触发。"""

from __future__ import annotations

from datetime import UTC, date, datetime, timedelta
from typing import Any, cast
from zoneinfo import ZoneInfo

import pytest

from server.contexts.governance.api import (
    CounterpartyRule,
    GrantCondition,
    GrantInvalid,
    GrantSchedule,
    GrantScope,
    GrantStateConflict,
)
from server.contexts.governance.grants.domain.conditions import (
    busy_overlap,
    in_working_hours,
    relation_holds,
    week_start,
)
from server.contexts.governance.grants.domain.model import (
    GrantLimits,
    check_schedule_effect,
    check_scope,
    move,
    with_schedule_cap,
)
from server.contexts.governance.grants.domain.schedule import next_run, run_key
from server.contexts.governance.grants.domain.wording import SUMMARY_MAX, summarize

SH = ZoneInfo("Asia/Shanghai")
NOW = datetime(2026, 12, 1, 2, 0, tzinfo=UTC)  # 上海周二 10:00
RESPOND = "outbound.respond_invite"
MAIL = "outbound.send_mail"
CATALOG = {RESPOND: frozenset({"commitment"}), MAIL: frozenset({"outward"}),
           "outbound.send_message": frozenset({"outward"})}
ZHOU = CounterpartyRule("contact", "c:1", "老周")
HOURS = GrantCondition("working_hours", {"start": "09:00", "end": "18:00", "weekdays": "1-5"})
LIMITS = GrantLimits()


def scope(*, effect: str = "commitment", actions: tuple[str, ...] = (RESPOND,),
          conditions: tuple[GrantCondition, ...] = (), until: datetime | None = None,
          rules: tuple[CounterpartyRule, ...] = (ZHOU,),
          schedule: GrantSchedule | None = None) -> GrantScope:
    """造一个范围。"""
    return GrantScope(effect=cast("Any", effect), actions=actions, counterparty_rules=rules,
                      conditions=conditions, until=until or NOW + timedelta(days=30),
                      schedule=schedule)


def check(s: GrantScope) -> None:
    """按默认上限校验。"""
    check_scope(s, catalog=CATALOG, now=NOW, tz=SH, limits=LIMITS)


def test_state_machine() -> None:
    """建议 → 生效 → 收回 / 到期；到期可延期；不合法的迁移冲突。"""
    assert move("proposed", "confirm") == "active"
    assert move("active", "revoke") == "revoked"
    assert move("expired", "extend") == "active"
    assert move("proposed", "expire_proposal") == "expired"
    for state, op in (("revoked", "confirm"), ("revoked", "extend"), ("proposed", "extend"),
                      ("expired", "revoke"), ("active", "discard")):
        with pytest.raises(GrantStateConflict):
            move(cast("Any", state), cast("Any", op))


def test_check_scope_accepts_valid() -> None:
    """合规的范围不抛。"""
    check(scope(conditions=(HOURS, GrantCondition("no_conflict", {}))))


@pytest.mark.parametrize("bad", [
    scope(actions=()),
    scope(actions=("agenda.create_todo",)),
    scope(actions=(RESPOND, RESPOND)),
    scope(effect="outward"),
    scope(rules=(CounterpartyRule("relation", "colleague", "同事"),)),
    scope(rules=tuple(CounterpartyRule("contact", f"c:{i}", "x") for i in range(21))),
    scope(conditions=(HOURS, HOURS)),
    scope(conditions=(GrantCondition("max_per_week", {"n": "51"}),)),
    scope(conditions=(GrantCondition("max_per_week", {"n": "0"}),)),
    scope(conditions=(GrantCondition("working_hours", {"start": "18:00", "end": "09:00",
                                                       "weekdays": "1-5"}),)),
    scope(conditions=(GrantCondition("working_hours", {"start": "09:00", "end": "18:00",
                                                       "weekdays": "5-1"}),)),
    scope(conditions=(GrantCondition("no_conflict", {"x": "1"}),)),
    scope(until=NOW),
    scope(until=NOW + timedelta(days=366)),
], ids=lambda s: repr(s)[:40])
def test_check_scope_rejects(bad: GrantScope) -> None:
    """七条规则里任何一条不过都是 ``GrantInvalid``。"""
    with pytest.raises(GrantInvalid):
        check(bad)


def test_window_conditions_need_window_actions() -> None:
    """发邮件没有时间窗：带 working_hours 抛错。"""
    with pytest.raises(GrantInvalid, match="working_hours"):
        check(scope(effect="outward", actions=(MAIL,), conditions=(HOURS,)))


def test_schedule_only_outward_and_on_before_until() -> None:
    """时间表只给对外的授权；一次性日期不晚于到期那天。"""
    weekly = GrantSchedule("weekly", "09:00", 1, "把上周小结发给合伙人")
    with pytest.raises(GrantInvalid, match="schedule"):
        check_schedule_effect(scope(schedule=weekly))
    check_schedule_effect(scope(effect="outward", actions=(MAIL,), schedule=weekly))
    check(scope(effect="outward", actions=(MAIL,), schedule=weekly))
    late = GrantSchedule("once", "09:00", 0, "催老李", on=date(2027, 1, 5))
    with pytest.raises(GrantInvalid, match="schedule"):
        check(scope(effect="outward", actions=(MAIL,), schedule=late,
                    until=NOW + timedelta(days=10)))


def test_schedule_cap_added() -> None:
    """带时间表又没写次数上限的，补一条每周 1 次。"""
    weekly = GrantSchedule("weekly", "09:00", 1, "小结")
    capped = with_schedule_cap(scope(effect="outward", actions=(MAIL,), schedule=weekly))
    assert [(c.kind, dict(c.params)) for c in capped.conditions] == [("max_per_week", {"n": "1"})]
    plain = scope()
    assert with_schedule_cap(plain) is plain


def test_working_hours_owner_timezone() -> None:
    """按主人时区：上海周二 9:30–10:30 在内；跨日、周六、18:30 结束都不在。"""
    p = HOURS.params
    assert in_working_hours(p, (datetime(2026, 12, 1, 1, 30, tzinfo=UTC),
                                datetime(2026, 12, 1, 2, 30, tzinfo=UTC)), SH)
    assert not in_working_hours(p, (datetime(2026, 12, 1, 9, 30, tzinfo=UTC),
                                    datetime(2026, 12, 1, 10, 30, tzinfo=UTC)), SH)
    assert not in_working_hours(p, (datetime(2026, 12, 5, 2, tzinfo=UTC),
                                    datetime(2026, 12, 5, 3, tzinfo=UTC)), SH)
    assert not in_working_hours(p, (datetime(2026, 12, 1, 9, 30, tzinfo=UTC),
                                    datetime(2026, 12, 1, 10, 30, tzinfo=UTC)), SH)
    assert not in_working_hours(p, None, SH)
    discrete = {"start": "09:00", "end": "18:00", "weekdays": "1,3,5"}
    assert not in_working_hours(discrete, (datetime(2026, 12, 1, 2, tzinfo=UTC),
                                           datetime(2026, 12, 1, 3, tzinfo=UTC)), SH)


def test_week_start_monday_owner_tz() -> None:
    """上海周日 23:59 还算上一周；周一 0:00 起算新一周。"""
    sunday = datetime(2026, 12, 6, 15, 59, tzinfo=UTC)
    monday = datetime(2026, 12, 6, 16, 0, tzinfo=UTC)
    assert week_start(sunday, SH).date() == date(2026, 11, 30)
    assert week_start(monday, SH) == monday


def test_busy_overlap() -> None:
    """重叠的忙日程才算；被回应的那条与空闲的不算；没窗口当判不了。"""
    w = (datetime(2026, 12, 2, 6, tzinfo=UTC), datetime(2026, 12, 2, 7, tzinfo=UTC))
    ev = ("e1", datetime(2026, 12, 2, 6, 30, tzinfo=UTC), datetime(2026, 12, 2, 7, 30, tzinfo=UTC))
    assert busy_overlap([(*ev, True)], w, None)
    assert not busy_overlap([(*ev, True)], w, "e1")
    assert not busy_overlap([(*ev, False)], w, None)
    edge = ("e2", w[1], w[1] + timedelta(hours=1), True)
    assert not busy_overlap([edge], w, None)
    assert busy_overlap([], None, None)


def test_relation_holds_only_sound_one_hop() -> None:
    """关系只认一跳、主人说的或核实的、可信标签；两个方向都认。"""
    good = ("ent_zhou", "rel.colleague", "ent_self", "owner_said", "owner", 1)
    assert relation_holds([good], counterparty_id="ent_zhou", predicate="rel.colleague")
    rev = ("ent_self", "rel.colleague", "ent_zhou", "verified", "verified", 1)
    assert relation_holds([rev], counterparty_id="ent_zhou", predicate="rel.colleague")
    for bad in (("ent_zhou", "rel.colleague", "ent_self", "pending", "owner", 1),
                ("ent_zhou", "rel.colleague", "ent_self", "owner_said", "external", 1),
                ("ent_zhou", "rel.colleague", "ent_self", "owner_said", "owner", 2),
                ("ent_zhou", "rel.friend", "ent_self", "owner_said", "owner", 1),
                ("ent_zhou", "rel.colleague", "ent_li", "owner_said", "owner", 1)):
        assert not relation_holds([bad], counterparty_id="ent_zhou", predicate="rel.colleague")


def test_summary_generated_from_structure() -> None:
    """复述由结构生成，≤120 字，含对象、条件、动作、到期日。"""
    text = summarize(scope(conditions=(HOURS, GrantCondition("no_conflict", {})),
                           until=datetime(2027, 3, 1, 15, 59, tzinfo=UTC)), SH)
    assert text == ("老周：周一至周五 09:00–18:00、不和已有日程冲突时直接回复会议邀请，"
                    "到 2027-03-01")
    many = tuple(CounterpartyRule("contact", f"c:{i}", f"很长名字的联系人{i}") for i in range(20))
    long = summarize(scope(rules=many, conditions=(HOURS,)), SH)
    assert len(long) <= SUMMARY_MAX and "等 20 位" in long and "2026-12-31" in long


def test_next_run_weekly_monthly_once() -> None:
    """周一 09:00、每月 5 日、一次性；过期前没有了交回 None。"""
    until = NOW + timedelta(days=60)
    weekly = GrantSchedule("weekly", "09:00", 1, "小结")
    assert next_run(weekly, after=NOW, until=until, tz=SH) == datetime(2026, 12, 7, 1, tzinfo=UTC)
    on_time = datetime(2026, 12, 7, 1, tzinfo=UTC)
    assert next_run(weekly, after=on_time, until=until, tz=SH) == on_time + timedelta(days=7)
    monthly = GrantSchedule("monthly", "08:00", 5, "月报")
    assert next_run(monthly, after=NOW, until=until, tz=SH) == datetime(2026, 12, 5, 0,
                                                                         tzinfo=UTC)
    after_dec = datetime(2026, 12, 5, 1, tzinfo=UTC)
    assert next_run(monthly, after=after_dec, until=until, tz=SH) == datetime(2027, 1, 5, 0,
                                                                              tzinfo=UTC)
    once = GrantSchedule("once", "09:00", 0, "催老李", on=date(2026, 12, 3))
    first = next_run(once, after=NOW, until=until, tz=SH)
    assert first == datetime(2026, 12, 3, 1, tzinfo=UTC)
    assert next_run(once, after=first, until=until, tz=SH) is None
    assert next_run(weekly, after=NOW, until=NOW + timedelta(days=2), tz=SH) is None
    assert run_key("grt_1", on_time, SH) == "grant:grt_1:2026-12-07"
