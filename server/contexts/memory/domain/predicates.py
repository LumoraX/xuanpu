"""谓词表：断言说的是哪一种事。

表里的谓词各有中英文名，检索时用中文名；另有三种前缀：

- ``rel.``：与另一个实体的关系，值是那个实体的 id（如 ``rel.colleague``）；
- ``pref.``：主人的偏好（如 ``pref.briefing``）；``prefers`` 也算偏好；
- ``note.``：随手记的备注。

敏感谓词（住址、健康、家庭、财务）关于别人时标签至少 ``private``，
见 ``provenance.effective_label``。
"""

from __future__ import annotations

import re
from dataclasses import dataclass
from typing import Literal

from server.contexts.memory.domain.errors import UnknownPredicate

Locale = Literal["zh", "en"]


@dataclass(frozen=True)
class PredicateInfo:
    """一个谓词的中英文名与是否敏感。"""

    zh: str
    en: str
    sensitive: bool = False


PREDICATES: dict[str, PredicateInfo] = {
    "works_at": PredicateInfo("任职于", "works at"),
    "title": PredicateInfo("职务", "title"),
    "department": PredicateInfo("部门", "department"),
    "city": PredicateInfo("城市", "city"),
    "birthday": PredicateInfo("生日", "birthday"),
    "gender": PredicateInfo("性别", "gender"),
    "occupation": PredicateInfo("职业", "occupation"),
    "current_focus": PredicateInfo("最近在忙", "current focus"),
    "contact.phone": PredicateInfo("电话", "phone"),
    "contact.email": PredicateInfo("邮箱", "email"),
    "contact.im": PredicateInfo("即时通讯", "instant messaging"),
    "contact.address": PredicateInfo("住址", "address", sensitive=True),
    "health": PredicateInfo("健康", "health", sensitive=True),
    "family": PredicateInfo("家庭", "family", sensitive=True),
    "finance": PredicateInfo("财务", "finance", sensitive=True),
    "prefers": PredicateInfo("偏好", "prefers"),
    "pref.key_people": PredicateInfo("最要紧的人", "key people"),
    "note.text": PredicateInfo("备注", "note"),
}
"""固定谓词表。只增不删：已记下的断言引用这些名字。"""

PREFIXES = ("rel.", "pref.", "note.")
"""带后缀的谓词前缀；``rel.*`` 的值是实体 id。"""

_PREFIX_NAMES: dict[str, PredicateInfo] = {
    "rel.": PredicateInfo("关系", "relation"),
    "pref.": PredicateInfo("偏好", "preference"),
    "note.": PredicateInfo("备注", "note"),
}

_SUFFIX = re.compile(r"[a-z0-9_.]+")


def _prefix_of(predicate: str) -> str | None:
    """谓词带的前缀；后缀合法时返回前缀，否则 None。"""
    for prefix in PREFIXES:
        if predicate.startswith(prefix):
            suffix = predicate[len(prefix):]
            return prefix if _SUFFIX.fullmatch(suffix) else None
    return None


def check_predicate(predicate: str) -> None:
    """谓词必须在表里，或是前缀加非空的 ``[a-z0-9_.]+`` 后缀，否则抛 ``UnknownPredicate``。"""
    if predicate in PREDICATES or _prefix_of(predicate) is not None:
        return
    # 文案不带谓词原文：谓词可能是调用方拼进来的任意文字
    raise UnknownPredicate("不认识的谓词：请用谓词表里的，或 rel.、pref.、note. 加小写后缀")


def is_preference(predicate: str) -> bool:
    """是不是偏好：``prefers`` 或 ``pref.`` 前缀。"""
    return predicate == "prefers" or predicate.startswith("pref.")


def is_relation(predicate: str) -> bool:
    """是不是关系（值是实体 id）。"""
    return predicate.startswith("rel.")


def is_sensitive(predicate: str) -> bool:
    """是不是敏感谓词；不在表里的（含前缀谓词）都不算。"""
    info = PREDICATES.get(predicate)
    return info is not None and info.sensitive


def predicate_text(predicate: str, locale: Locale = "zh") -> str:
    """谓词进检索用的名字：表里的取对应语言名；前缀谓词取前缀名加空格加后缀。

    Raises:
        UnknownPredicate: 谓词不合法。
    """
    info = PREDICATES.get(predicate)
    if info is None:
        prefix = _prefix_of(predicate)
        if prefix is None:
            raise UnknownPredicate("不认识的谓词：请用谓词表里的，或 rel.、pref.、note. 加小写后缀")
        head = _PREFIX_NAMES[prefix]
        name = head.zh if locale == "zh" else head.en
        return f"{name} {predicate[len(prefix):]}"
    return info.zh if locale == "zh" else info.en
