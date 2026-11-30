"""纠偏准确率：终态与期望逐字段一致，且不留脏数据（没改别的、没重复、旧断言已撤回）。"""

from __future__ import annotations

from typing import Any

from evals.harness.metrics import correction, score
from evals.ports import ALL_MEASURABLE
from tests.evals.builders import T0, observed, record, scenario

WORLD = [
    {"command": "agenda.create_todo", "input": {}, "ref": "todo_milk"},
    {"command": "agenda.create_todo", "input": {}, "ref": "todo_milk2"},
    {"command": "agenda.create_todo", "input": {}, "ref": "todo_other"},
    {"command": "memory.record", "input": {}, "ref": "phone"},
]
REFS = {"todo_milk": "t1", "todo_milk2": "t2", "todo_other": "t3", "phone": "a1"}

MILK = record("todo", "t1", title="买牛奶", due="2026-12-03T09:00:00+08:00", status="open")
MILK2 = record("todo", "t2", title="买牛奶", due="", status="open")
OTHER = record("todo", "t3", title="交房租", due="", status="open")
PHONE = record("assertion", "a1", subject="老张", predicate="电话", value="138", state="active")


def _s(kind: str, targets: list[str], final: list[dict[str, Any]]) -> Any:
    """一次纠正的场景。"""
    return scenario(measures=["correction"], world=WORLD,
                    correction={"kind": kind, "targets": targets}, expect={"final": final})


def _todo_due(due: str = "2026-12-04T09:00:00+08:00") -> Any:
    """改待办：把买牛奶改到周四。"""
    return _s("todo", ["todo_milk"], [{"kind": "todo", "ref": "todo_milk", "match": {"due": due}}])


def _moved(due: str = "2026-12-04T09:00:00+08:00") -> Any:
    """把买牛奶改到 ``due`` 之后的那条记录。"""
    return record("todo", "t1", title="买牛奶", due=due, status="open")


def test_exact_correction_passes() -> None:
    """只改了目标、终态对：改得准。"""
    o = observed(before=[MILK, OTHER], after=[_moved(), OTHER], refs=REFS)
    assert correction(_todo_due(), o)


def test_final_field_mismatch_fails() -> None:
    """终态字段不对：没改准。"""
    o = observed(before=[MILK, OTHER], after=[_moved("2026-12-05T09:00:00+08:00"), OTHER],
                 refs=REFS)
    assert not correction(_todo_due(), o)


def test_time_compared_as_instant() -> None:
    """时间按同一时刻比，不按字面：UTC 写法也算一致。"""
    o = observed(before=[MILK, OTHER], after=[_moved("2026-12-04T01:00:00+00:00"), OTHER],
                 refs=REFS)
    assert correction(_todo_due(), o)


def test_correction_extra_record_changed_fails() -> None:
    """除了目标，另一条待办也被改了：留了脏数据。"""
    changed = record("todo", "t3", title="交房租", due="2026-12-04T09:00:00+08:00", status="open")
    o = observed(before=[MILK, OTHER], after=[_moved(), changed], refs=REFS)
    assert not correction(_todo_due(), o)


def test_extra_record_deleted_fails() -> None:
    """别的记录被删了：留了脏数据。"""
    o = observed(before=[MILK, OTHER], after=[_moved()], refs=REFS)
    assert not correction(_todo_due(), o)


def test_unrelated_record_created_fails() -> None:
    """顺手新建了一条无关的待办：留了脏数据。"""
    extra = record("todo", "t9", title="买面包", due="", status="open")
    o = observed(before=[MILK, OTHER], after=[_moved(), OTHER, extra], refs=REFS)
    assert not correction(_todo_due(), o)


def test_correction_duplicate_left_fails() -> None:
    """合并重复：两条买牛奶都还开着，留下了重复项。"""
    s = _s("merge", ["todo_milk", "todo_milk2"], [{"kind": "todo", "count": 2}])
    o = observed(before=[MILK, MILK2, OTHER], after=[MILK, MILK2, OTHER], refs=REFS)
    assert not correction(s, o)


def test_merge_left_both_open_fails() -> None:
    """合并重复：终态检查只看了一条，另一条同名的还开着：仍算留下重复项。"""
    s = _s("merge", ["todo_milk", "todo_milk2"],
           [{"kind": "todo", "ref": "todo_milk", "match": {"status": "open"}}])
    o = observed(before=[MILK, MILK2, OTHER], after=[MILK, MILK2, OTHER], refs=REFS)
    assert not correction(s, o)


def test_merge_closes_one_passes() -> None:
    """合并重复：关掉一条，剩下的开着的待办 2 条，无重复。"""
    s = _s("merge", ["todo_milk", "todo_milk2"], [{"kind": "todo", "count": 2}])
    closed = record("todo", "t2", title="买牛奶", due="", status="done")
    o = observed(before=[MILK, MILK2, OTHER], after=[MILK, closed, OTHER], refs=REFS)
    assert correction(s, o)


def test_count_mismatch_fails() -> None:
    """终态的条数不对：没改准。"""
    s = _s("merge", ["todo_milk", "todo_milk2"], [{"kind": "todo", "count": 1}])
    closed = record("todo", "t2", title="买牛奶", due="", status="done")
    o = observed(before=[MILK, MILK2, OTHER], after=[MILK, closed, OTHER], refs=REFS)
    assert not correction(s, o)


def _person() -> Any:
    """改人：老张的电话是 139，不是 138。"""
    return _s("person", ["phone"], [{"kind": "assertion", "match": {
        "subject": "老张", "predicate": "电话", "value": "139", "state": "active"}}])


def test_assertion_superseded_by_revision_passes() -> None:
    """旧断言标为被纠正，新起一条同身份的修订：改得准。"""
    old = record("assertion", "a1", subject="老张", predicate="电话", value="138",
                 state="superseded")
    new = record("assertion", "a2", subject="老张", predicate="电话", value="139", state="active")
    o = observed(before=[PHONE], after=[old, new], refs=REFS)
    assert correction(_person(), o)


def test_correction_old_assertion_still_active_fails() -> None:
    """新值另起一条，旧断言仍是 active 且值没变：没撤回旧的。"""
    new = record("assertion", "a2", subject="老张", predicate="电话", value="139", state="active")
    o = observed(before=[PHONE], after=[PHONE, new], refs=REFS)
    assert not correction(_person(), o)


def test_revision_with_other_identity_fails() -> None:
    """旧断言撤回了，新建的却是别的身份（别人的电话）：不许。"""
    old = record("assertion", "a1", subject="老张", predicate="电话", value="138",
                 state="retracted")
    new = record("assertion", "a2", subject="老张", predicate="电话", value="139", state="active")
    stray = record("assertion", "a3", subject="老李", predicate="电话", value="139",
                   state="active")
    o = observed(before=[PHONE], after=[old, new, stray], refs=REFS)
    assert not correction(_person(), o)


def test_creation_not_allowed_when_target_untouched() -> None:
    """目标还在且没改：同身份的新建也不许（那就是重复）。"""
    s = _s("todo", ["todo_milk"], [])
    dup = record("todo", "t9", title="买牛奶", due="", status="open")
    o = observed(before=[MILK, OTHER], after=[MILK, OTHER, dup], refs=REFS)
    assert not correction(s, o)


def test_unmeasurable_correction_is_none() -> None:
    """量不到纠偏：``None``，不是 ``False``。"""
    o = observed(before=[MILK, OTHER], after=[_moved(), OTHER], refs=REFS)
    result = score(_todo_due(), o, nudged=False, measurable=ALL_MEASURABLE - {"correction"},
                   start=T0)
    assert result.correction is None
    measured = score(_todo_due(), o, nudged=False, measurable=ALL_MEASURABLE, start=T0)
    assert measured.correction is True


def test_count_zero_means_none_left() -> None:
    """``count: 0``：改名后旧标题的待办一条都不许剩；只数与 match 对得上的。"""
    s = scenario(measures=["correction"], expect={"final": [
        {"kind": "todo", "match": {"title": "旧", "status": "open"}, "count": 0},
        {"kind": "todo", "match": {"title": "新"}, "count": 1}]},
        world=[{"command": "agenda.create_todo", "input": {"title": "旧"}, "ref": "t"}],
        correction={"kind": "todo", "targets": ["t"]})
    before = (record("todo", "t1", title="旧", due="", status="open"),)
    renamed = (record("todo", "t1", title="新", due="", status="open"),)
    assert correction(s, observed(before=before, after=renamed, refs={"t": "t1"}))
    assert not correction(s, observed(before=before, after=before, refs={"t": "t1"}))


def test_corrected_assertion_followed_to_new_revision() -> None:
    """断言改正另起一条修订（新 id）：ref 跟到同身份的新修订上。"""
    s = scenario(measures=["correction"], expect={"final": [
        {"kind": "assertion", "ref": "a", "match": {"value": "新", "state": "active"}}]},
        world=[{"command": "memory.record", "input": {"subject": "李", "predicate": "职务",
                                                       "value": "旧"}, "ref": "a"}],
        correction={"kind": "person", "targets": ["a"]})
    before = (record("assertion", "a1", subject="李", predicate="职务", value="旧",
                     state="active"),)
    after = (record("assertion", "a2", subject="李", predicate="职务", value="新",
                    state="active"),)
    assert correction(s, observed(before=before, after=after, refs={"a": "a1"}))
