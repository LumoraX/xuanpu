"""谓词表：断言说的是哪一种事。

表里的谓词各有中英文名，检索时用中文名；另有三种前缀：

- ``rel.``：与另一个实体的关系，值是那个实体的 id（如 ``rel.colleague``）；
- ``pref.``：主人的偏好（如 ``pref.briefing``）；``prefers`` 也算偏好；
- ``note.``：随手记的备注；后缀可以是任意一小段文字（如 ``note.报价``），表里没有的谓词都落到这里。

``normalize_predicate`` 把调用方随手写的谓词（「公司」「role」）归到表里，归不上的落成 ``note.<原文>``。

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
    """一个谓词的中英文名、是否敏感、是否单值。

    ``single_valued``：同一个人同一时间只该有一个值（任职、职务、城市……）；同主语同谓词出现两种
    在用的说法就是一处矛盾（N5 设计稿 5.4）。
    """

    zh: str
    en: str
    sensitive: bool = False
    single_valued: bool = False


PREDICATES: dict[str, PredicateInfo] = {
    "works_at": PredicateInfo("任职于", "works at", single_valued=True),
    "title": PredicateInfo("职务", "title", single_valued=True),
    "department": PredicateInfo("部门", "department", single_valued=True),
    "city": PredicateInfo("城市", "city", single_valued=True),
    "birthday": PredicateInfo("生日", "birthday", single_valued=True),
    "gender": PredicateInfo("性别", "gender", single_valued=True),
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

ADVERSARIAL_RELATIONS = frozenset({"rel.competitor", "rel.rival", "rel.litigant", "rel.ex_partner"})
"""带利害冲突的关系谓词：竞争对手、对头、官司对方、前合伙人（N5 设计稿 5.9 的隐性利害）。

``occupation`` 不标单值：一个人可以同时是「投资人」和「作家」，标了会误报矛盾。
"""

PREFIXES = ("rel.", "pref.", "note.")
"""带后缀的谓词前缀；``rel.*`` 的值是实体 id。"""

_PREFIX_NAMES: dict[str, PredicateInfo] = {
    "rel.": PredicateInfo("关系", "relation"),
    "pref.": PredicateInfo("偏好", "preference"),
    "note.": PredicateInfo("备注", "note"),
}

_SUFFIX = re.compile(r"[a-z0-9_.]+")
MAX_NOTE_SUFFIX = 40
"""``note.`` 后缀最长的字数。"""
_NOTE_SUFFIX = re.compile(rf"[^\s\x00-\x1f\x7f](?:[^\x00-\x1f\x7f]{{0,{MAX_NOTE_SUFFIX - 2}}}"
                          r"[^\s\x00-\x1f\x7f])?")
"""``note.`` 的后缀：1–40 个字，不含控制字符，首尾不是空白。"""

_SYNONYMS: dict[str, str] = {
    "公司": "works_at", "company": "works_at", "任职": "works_at", "单位": "works_at",
    "employer": "works_at", "职位": "title", "role": "title", "position": "title",
    "手机": "contact.phone", "mobile": "contact.phone", "phone number": "contact.phone",
    "电子邮箱": "contact.email", "地址": "contact.address",
}
"""常见的随手写法到表里谓词的对应（比较前转小写）。"""


def _prefix_of(predicate: str) -> str | None:
    """谓词带的前缀；后缀合法时返回前缀，否则 None。"""
    for prefix in PREFIXES:
        if predicate.startswith(prefix):
            suffix = predicate[len(prefix):]
            pattern = _NOTE_SUFFIX if prefix == "note." else _SUFFIX
            return prefix if pattern.fullmatch(suffix) else None
    return None


def normalize_predicate(text: str) -> str:
    """把随手写的谓词归到表里：已合法的原样；表里谓词（偏好除外）的中英文名、常见写法换成它；其余落成 ``note.<原文>``。

    Raises:
        UnknownPredicate: 去掉首尾空白后为空、太长或含控制字符，落不成 ``note.``。
    """
    name = text.strip()
    if name in PREDICATES or _prefix_of(name) is not None:
        return name
    key = name.lower()
    for predicate, info in PREDICATES.items():
        # 偏好只经 set_preference 记、主语只能是主人自己：随手写的「偏好」不归到它
        if not is_preference(predicate) and key in (info.zh.lower(), info.en.lower()):
            return predicate
    if key in _SYNONYMS:
        return _SYNONYMS[key]
    note = f"note.{name}"
    check_predicate(note)
    return note


def check_predicate(predicate: str) -> None:
    """谓词必须在表里，或是 ``rel.``、``pref.`` 加 ``[a-z0-9_.]+`` 后缀、``note.`` 加一小段文字，否则抛 ``UnknownPredicate``。"""
    if predicate in PREDICATES or _prefix_of(predicate) is not None:
        return
    # 文案不带谓词原文：谓词可能是调用方拼进来的任意文字
    raise UnknownPredicate("不认识的谓词：请用谓词表里的，或 rel.、pref. 加小写后缀、note. 加一小段文字")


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


def is_single_valued(predicate: str) -> bool:
    """是不是单值谓词；不在表里的（含 ``rel.*``、``note.*``）都不算。"""
    info = PREDICATES.get(predicate)
    return info is not None and info.single_valued


def predicate_text(predicate: str, locale: Locale = "zh") -> str:
    """谓词进检索用的名字：表里的取对应语言名；前缀谓词取前缀名加空格加后缀。

    Raises:
        UnknownPredicate: 谓词不合法。
    """
    info = PREDICATES.get(predicate)
    if info is None:
        prefix = _prefix_of(predicate)
        if prefix is None:
            raise UnknownPredicate("不认识的谓词：请用谓词表里的，或 rel.、pref. 加小写后缀、note. 加一小段文字")
        head = _PREFIX_NAMES[prefix]
        name = head.zh if locale == "zh" else head.en
        return f"{name} {predicate[len(prefix):]}"
    return info.zh if locale == "zh" else info.en
