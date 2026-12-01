"""事务领域层（纯 Python）的测试：记录往返、撞车、时间规则、参与人、标签与配置段。"""

from __future__ import annotations

import json
from datetime import UTC, date, datetime, timedelta
from typing import TYPE_CHECKING, Any
from zoneinfo import ZoneInfo

import pytest
from pydantic import ValidationError

from server.contexts.agenda.api import Conflict
from server.contexts.agenda.domain.conflicts import Slot, detect_conflicts, involving
from server.contexts.agenda.domain.errors import AgendaRuleError
from server.contexts.agenda.domain.participants import others, split_attendees
from server.contexts.agenda.domain.records import (
    CommitmentRecord,
    EventRecord,
    InvitationRecord,
    LinkRecord,
    MatterRecord,
    ReminderRecord,
    TodoRecord,
    check_description,
    check_span,
    check_title,
    external_ref,
    new_id,
    parse_external_ref,
    require_aware,
    weakest_label,
)
from server.contexts.agenda.domain.timing import (
    commitment_marks,
    local_day,
    reminder_after_fire,
    retry_delay,
)
from server.kernel.config_sections.agenda import AgendaSection
from server.kernel.scope import EXTERNAL_LABEL, OWNER_LABEL, Compartment, Label

if TYPE_CHECKING:
    from collections.abc import Callable

SHANGHAI = ZoneInfo("Asia/Shanghai")
T0 = datetime(2026, 12, 1, 9, 0, tzinfo=SHANGHAI)


def _records() -> list[Any]:
    """每种记录各造一条，时间故意用上海时区，验证落库时转成 UTC。"""
    return [
        TodoRecord(new_id("td"), "交报销单", "发票在抽屉", "open", T0, "mt_1", "owner",
                   "pending_push", "fake.todo", 2, "source_write_failed"),
        EventRecord(new_id("ev"), "评审", "", T0, T0 + timedelta(hours=1), "Asia/Shanghai",
                    False, None, "iv_1", ("老张", "小李"), "owner", "local", None, 0, None),
        ReminderRecord(new_id("rm"), "喝水", T0, "Asia/Shanghai", "daily", "scheduled",
                       None, "td_1"),
        MatterRecord(new_id("mt"), "搬家", "年底前", "active"),
        CommitmentRecord(new_id("cm"), "owner_promised", "老张", "ent_1", "周五前给报价",
                         T0, "open", "mt_1", "msg_1"),
        InvitationRecord(new_id("iv"), "评审", ("老张",), T0, T0 + timedelta(hours=1),
                         "周二上午评审，可以吗？", "ev_1", "drafted"),
        LinkRecord(external_ref("fake.calendar", "a:b"), "event", "fake.calendar", "a:b",
                   "mt_1", None, "ev_1", "带上合同", "Asia/Shanghai"),
    ]


def test_records_round_trip() -> None:
    """每种记录 from_body(to_body()) 往返相等；时间存成 UTC ISO 字符串，正文可以 JSON 化。"""
    for record in _records():
        body = record.to_body()
        json.dumps(body)
        assert "id" not in body
        assert type(record).from_body(record.id, body) == record
    todo_body = _records()[0].to_body()
    assert todo_body["due_at"] == "2026-12-01T01:00:00+00:00"
    event_body = _records()[1].to_body()
    assert event_body["attendees"] == ["老张", "小李"]


def test_record_from_body_rejects_missing_and_unknown_keys() -> None:
    """正文缺字段或多出不认识的字段都报错，不悄悄补默认值。"""
    matter = MatterRecord("mt_1", "搬家", "", "active")
    body = matter.to_body()
    with pytest.raises(ValueError, match="缺"):
        MatterRecord.from_body("mt_1", {k: v for k, v in body.items() if k != "status"})
    with pytest.raises(ValueError, match="不认识"):
        MatterRecord.from_body("mt_1", {**body, "colour": "red"})


def test_ids_and_external_refs() -> None:
    """本地 id 是前缀加 ULID；外部引用的 external_id 可以含冒号，source_id 不行。"""
    assert new_id("td").startswith("td_") and len(new_id("td")) == 3 + 26
    ref = external_ref("fake.calendar", "x:y:z")
    assert ref == "ext:fake.calendar:x:y:z"
    assert parse_external_ref(ref) == ("fake.calendar", "x:y:z")
    assert parse_external_ref("ev_01") is None
    assert parse_external_ref("ext:only") is None
    with pytest.raises(ValueError, match="冒号"):
        external_ref("a:b", "1")


def test_conflicts_product_example() -> None:
    """产品例子：8:30–8:50 与 9:00–10:00 过紧 10 分钟；9:30–10:30 不撞；加 9:45–10:15 与它重叠。"""
    day = datetime(2026, 12, 1, tzinfo=UTC)
    a = Slot("a", day + timedelta(hours=8, minutes=30), day + timedelta(hours=8, minutes=50))
    b = Slot("b", day + timedelta(hours=9), day + timedelta(hours=10))
    assert detect_conflicts([b, a], 30) == [Conflict("tight", "a", "b", 10)]
    b2 = Slot("b2", day + timedelta(hours=9, minutes=30), day + timedelta(hours=10, minutes=30))
    assert detect_conflicts([b2], 30) == []
    c = Slot("c", day + timedelta(hours=9, minutes=45), day + timedelta(hours=10, minutes=15))
    found = detect_conflicts([b2, c], 30)
    assert Conflict("overlap", "b2", "c", None) in found
    assert involving(detect_conflicts([a, b, c], 30), "a") == [Conflict("tight", "a", "b", 10)]


def test_conflicts_all_pairs_and_floor() -> None:
    """长日程与后面每一条都比；间隔向下取整；背靠背记 tight 0。"""
    nine = datetime(2026, 12, 1, 9, tzinfo=UTC)
    big = Slot("A", nine, nine + timedelta(hours=3))
    short = Slot("B", nine + timedelta(minutes=30), nine + timedelta(hours=1))
    later = Slot("C", nine + timedelta(minutes=90), nine + timedelta(hours=2))
    assert detect_conflicts([later, big, short], 30) == [
        Conflict("overlap", "A", "B", None), Conflict("overlap", "A", "C", None)]
    assert Conflict("tight", "B", "C", 30) in detect_conflicts([later, big, short], 31)
    one = Slot("one", nine, nine + timedelta(minutes=10))
    two = Slot("two", nine + timedelta(minutes=19, seconds=59), nine + timedelta(minutes=40))
    assert detect_conflicts([one, two], 30) == [Conflict("tight", "one", "two", 9)]
    back = Slot("back", nine + timedelta(minutes=40), nine + timedelta(minutes=50))
    assert detect_conflicts([two, back], 30) == [Conflict("tight", "two", "back", 0)]
    # 同一时刻开始的按 ref 排，first_ref 是排在前面的那条
    same = Slot("aa", nine, nine + timedelta(minutes=5))
    assert detect_conflicts([one, same], 30) == [Conflict("overlap", "aa", "one", None)]


def test_retry_delay_schedule() -> None:
    """退避：1 分钟、5 分钟、30 分钟、2 小时、6 小时，之后每天一次。"""
    assert [retry_delay(n).total_seconds() for n in range(1, 8)] == [
        60, 300, 1800, 7200, 21600, 86400, 86400]
    with pytest.raises(ValueError):
        retry_delay(0)


def test_local_day_shanghai() -> None:
    """UTC 2026-12-01 16:00 在上海是 12-02，区间是上海当地 12-02 0 点到 12-03 0 点。"""
    day, start, end = local_day(datetime(2026, 12, 1, 16, tzinfo=UTC), "Asia/Shanghai")
    assert day == date(2026, 12, 2)
    assert start == datetime(2026, 12, 2, tzinfo=SHANGHAI)
    assert end == datetime(2026, 12, 3, tzinfo=SHANGHAI)
    with pytest.raises(AgendaRuleError, match="时区"):
        local_day(datetime(2026, 12, 1, tzinfo=UTC), "Mars/Base")


def test_reminder_after_fire_daily_missed() -> None:
    """每日提醒错过三天：这次只补最近一次，下一次排在将来的当地同一钟点。"""
    due = datetime(2026, 12, 1, 8, tzinfo=SHANGHAI)
    fired_at = datetime(2026, 12, 4, 9, tzinfo=SHANGHAI)
    this, upcoming = reminder_after_fire(due, "Asia/Shanghai", "daily", fired_at)
    assert this == datetime(2026, 12, 4, 8, tzinfo=SHANGHAI)
    assert upcoming == datetime(2026, 12, 5, 8, tzinfo=SHANGHAI)
    assert this.tzinfo is UTC and upcoming is not None and upcoming.tzinfo is UTC
    once, after = reminder_after_fire(due, "Asia/Shanghai", "once", fired_at)
    assert once == due and after is None


def test_reminder_after_fire_keeps_wall_clock_across_dst() -> None:
    """纽约 3 月夏令时开始前后，每日 9 点的提醒下一次仍是当地 9 点。"""
    new_york = ZoneInfo("America/New_York")
    due = datetime(2027, 3, 13, 9, tzinfo=new_york)
    this, upcoming = reminder_after_fire(due, "America/New_York", "daily",
                                         datetime(2027, 3, 13, 9, 0, 5, tzinfo=new_york))
    assert this == due
    assert upcoming is not None
    assert upcoming.astimezone(new_york).replace(tzinfo=None) == datetime(2027, 3, 14, 9)


def test_commitment_marks() -> None:
    """主人答应别人的：到期前 24 小时与到期各一次；别人答应主人的：只在到期时。"""
    now = datetime(2026, 12, 1, tzinfo=UTC)
    due = now + timedelta(days=3)
    assert commitment_marks("owner_promised", due, now) == [
        ("before", due - timedelta(hours=24)), ("due", due)]
    soon = now + timedelta(hours=2)
    assert commitment_marks("owner_promised", soon, now) == [("due", soon)]
    assert commitment_marks("promised_to_owner", due, now) == [("due", due)]
    past = now - timedelta(hours=1)
    assert commitment_marks("promised_to_owner", past, now) == [("due", now)]


def test_owner_aliases_are_not_others() -> None:
    """「我」、主人邮箱与显示名（大小写、首尾空白不同）都不算别人。"""
    assert others(("我", " Me ", "OWNER@x.com", "主人", "老张"),
                  email="owner@x.com", display_name="主人") == ("老张",)
    assert others(("老张",), email=None, display_name="") == ("老张",)
    assert split_attendees("老张, 小李；老张\n") == ("老张", "小李")
    assert split_attendees("  ") == ()


def test_rules_reject() -> None:
    """结束不晚于开始、没带时区、标题空白或过长、描述过长都抛 AgendaRuleError（也是 ValueError）。"""
    t = datetime(2026, 12, 1, tzinfo=UTC)
    cases: list[Callable[[], object]] = [
        lambda: check_span(t, t),
        lambda: check_title("  "),
        lambda: check_title("x" * 501),
        lambda: check_description("x" * 20_001),
    ]
    for case in cases:
        with pytest.raises(AgendaRuleError) as info:
            case()
        assert isinstance(info.value, ValueError)
        assert info.value.code == "agenda_invalid"
        assert info.value.status == 400
    with pytest.raises(AgendaRuleError, match="时区"):
        require_aware(t, datetime(2026, 12, 1))
    with pytest.raises(AgendaRuleError, match="时区"):
        check_span(datetime(2026, 12, 1), datetime(2026, 12, 2))
    assert check_title("x" * 500) == "x" * 500
    assert check_description("") == ""
    check_span(t, t + timedelta(seconds=1))


def test_weakest_label() -> None:
    """信任取最弱、敏感度取最高；隔间不同、空序列都报错。"""
    assert weakest_label([OWNER_LABEL, EXTERNAL_LABEL]) == EXTERNAL_LABEL
    assert weakest_label([OWNER_LABEL]) == OWNER_LABEL
    realm = Compartment("realm", "acme")
    merged = weakest_label([Label(realm, "verified", "private"),
                            Label(realm, "inferred", "normal")])
    assert merged == Label(realm, "inferred", "private")
    with pytest.raises(ValueError, match="隔间"):
        weakest_label([Label(realm, "verified"), Label(Compartment.private(), "owner")])
    with pytest.raises(ValueError):
        weakest_label([])


def test_section_defaults() -> None:
    """配置段默认值是设计稿钉死的值；拼错的键报错。"""
    section = AgendaSection()
    assert section.tight_gap_minutes == 30
    assert section.source_write_timeout_seconds == 10.0
    assert section.source_read_timeout_seconds == 3.0
    with pytest.raises(ValidationError):
        AgendaSection.model_validate({"tight_gap_minute": 10})
    with pytest.raises(ValidationError):
        AgendaSection(tight_gap_minutes=-1)
