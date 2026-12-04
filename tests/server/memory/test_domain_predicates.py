"""谓词表的测试：未知谓词、三种前缀、敏感谓词、偏好与关系的判定、检索用的名字。"""

from __future__ import annotations

import pytest

from server.contexts.memory.domain.errors import UnknownPredicate
from server.contexts.memory.domain.predicates import (
    PREDICATES,
    PREFIXES,
    check_predicate,
    is_preference,
    is_relation,
    is_sensitive,
    normalize_predicate,
    predicate_text,
)
from server.kernel.errors import InvalidRequestError

REQUIRED = (
    "works_at", "title", "department", "city", "birthday", "gender", "contact.phone",
    "contact.email", "contact.im", "contact.address", "health", "family", "finance",
    "occupation", "current_focus", "prefers", "pref.key_people", "note.text",
)


def test_table_has_required_predicates() -> None:
    """计划列出的谓词都在表里，且每个都有中英文名。"""
    for name in REQUIRED:
        info = PREDICATES[name]
        assert info.zh and info.en
    assert PREFIXES == ("rel.", "pref.", "note.")


@pytest.mark.parametrize("name", [*REQUIRED, "rel.colleague", "rel.reports_to",
                                  "pref.briefing", "pref.briefing.time", "note.meeting_1"])
def test_known_and_prefixed_pass(name: str) -> None:
    """表里的谓词与三种前缀加合法后缀都通过。"""
    check_predicate(name)


@pytest.mark.parametrize("name", ["", "likes", "Works_at", "rel.", "pref.", "note.",
                                  "rel.Colleague", "rel.同事", "pref.a b", "relx.colleague"])
def test_unknown_rejected(name: str) -> None:
    """不在表里、前缀后为空或含非法字符的都抛 UnknownPredicate（属于请求错误）。"""
    with pytest.raises(UnknownPredicate) as info:
        check_predicate(name)
    assert isinstance(info.value, InvalidRequestError)
    assert info.value.code == "unknown_predicate"


def test_preference_and_relation() -> None:
    """偏好是 prefers 或 pref. 前缀；关系是 rel. 前缀。"""
    assert is_preference("prefers") and is_preference("pref.briefing")
    assert is_preference("pref.key_people")
    assert not is_preference("prefers_tea") and not is_preference("works_at")
    assert is_relation("rel.colleague") and not is_relation("works_at")
    assert not is_relation("pref.briefing")


def test_sensitive() -> None:
    """住址、健康、家庭、财务是敏感谓词；电话与职务不是；前缀谓词不是。"""
    for name in ("contact.address", "health", "family", "finance"):
        assert is_sensitive(name)
    for name in ("contact.phone", "title", "rel.colleague", "pref.briefing", "unknown"):
        assert not is_sensitive(name)


def test_predicate_text() -> None:
    """表里的取中文名（或英文名）；前缀谓词取前缀名加后缀。"""
    assert predicate_text("works_at") == PREDICATES["works_at"].zh
    assert predicate_text("works_at", "en") == PREDICATES["works_at"].en
    assert predicate_text("rel.colleague") == "关系 colleague"
    assert predicate_text("pref.briefing", "en") == "preference briefing"
    with pytest.raises(UnknownPredicate):
        predicate_text("likes")


@pytest.mark.parametrize(("text", "expected"), [
    ("works_at", "works_at"), ("公司", "works_at"), ("Company", "works_at"), ("职务", "title"),
    ("邮箱", "contact.email"), (" 交期 ", "note.交期"), ("偏好", "note.偏好"),
    ("note.passport", "note.passport"), ("rel.colleague", "rel.colleague"),
])
def test_normalize_predicate(text: str, expected: str) -> None:
    """随手写的谓词归到表里；归不上的落成 note.<原文>；偏好不经这里归。"""
    assert normalize_predicate(text) == expected
    check_predicate(normalize_predicate(text))


@pytest.mark.parametrize("text", ["", "   ", "x" * 41, "a\x00b"])
def test_normalize_predicate_rejects(text: str) -> None:
    """空白、太长、含控制字符的落不成 note.，抛 UnknownPredicate。"""
    with pytest.raises(UnknownPredicate):
        normalize_predicate(text)


def test_single_valued_and_adversarial() -> None:
    """单值谓词恰是任职、职务、部门、城市、生日、性别；职业与前缀谓词不算（N5 设计稿 5.1）。"""
    from server.contexts.memory.domain.predicates import (
        ADVERSARIAL_RELATIONS,
        PREDICATES,
        is_single_valued,
    )

    assert {p for p in PREDICATES if is_single_valued(p)} == {
        "works_at", "title", "department", "city", "birthday", "gender"}
    assert not is_single_valued("occupation")
    assert not is_single_valued("rel.colleague") and not is_single_valued("note.报价")
    assert "rel.litigant" in ADVERSARIAL_RELATIONS and len(ADVERSARIAL_RELATIONS) == 4
