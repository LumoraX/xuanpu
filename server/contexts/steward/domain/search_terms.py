"""搜索词清洗：主人没提过的人名不随查询出网；第二版的 ``scrub`` 另删联系方式与别人的私事。"""

from __future__ import annotations

import re
import unicodedata
from dataclasses import dataclass
from typing import TYPE_CHECKING, Literal

if TYPE_CHECKING:
    from collections.abc import Collection


def scrub_query(query: str, *, owner_text: str, known_people: Collection[str]) -> str:
    """删掉出现在查询里、却没出现在主人原话里的已知人名，压空白；删空返回空串。"""
    cleaned = query
    # 先删长名，避免短名是长名子串时留下残片
    for name in sorted(known_people, key=len, reverse=True):
        if name and name in cleaned and name not in owner_text:
            cleaned = cleaned.replace(name, " ")
    return " ".join(cleaned.split())


# ---- 第二版（N4）：更严的清洗 ``scrub`` ----
#
# ``scrub_query`` 上面一字不改（第一版 ``turn_checks.web_search`` 在用）。``scrub`` 只会删得更多：
# 人名照 ``scrub_query`` 的办法（原话里逐字出现才留），另外删联系方式、主人自己的名字、私事词与
# 记忆里的私事值。删掉的词不记，只记原因。

PRIVATE_TOPICS: tuple[str, ...] = (
    "病", "手术", "住院", "怀孕", "离婚", "婚姻", "家人", "孩子", "住址", "电话", "工资", "收入",
    "存款", "负债", "体检",
)
"""问的一面是这些时算私事（设计稿第 5.2 节 PRIVATE）。"""

PRIVATE_WORDS: tuple[str, ...] = (
    *PRIVATE_TOPICS, "太太", "妻子", "丈夫", "老公", "老婆", "儿子", "女儿", "父母", "住在",
)
"""搜索词里要删的私事词（第 5.5 节第 4 条；「住在」是第 5.5 节用例 7 要求的加词）。"""

ASK_WINDOW = 10
"""私事词出现在原话「查」字之后多少个字以内，才算主人就是要查这个。"""

MAX_QUERY = 60
"""清洗后的搜索词至多几个字。"""

ScrubReason = Literal["person_not_said", "owner_name", "contact", "private_topic",
                      "private_value"]

_CONTACTS = (
    re.compile(r"(?<!\d)\d{17}[\dXx](?![\dXx])"),        # 身份证号
    re.compile(r"(?<!\d)\d{16,19}(?!\d)"),                # 卡号
    re.compile(r"(?<!\d)1[3-9]\d{9}(?!\d)"),              # 手机号
    re.compile(r"(?<!\d)0\d{2,3}-?\d{7,8}(?!\d)"),        # 座机
    re.compile(r"[\w.+-]+@[\w-]+(?:\.[\w-]+)+"),          # 邮箱
)


@dataclass(frozen=True)
class ScrubPolicy:
    """一次清洗的依据。

    Attributes:
        owner_text: 引出这次查证的主人原话（盯着的取开的那一句）。
        known_people: 记忆里的人名与别名、领会出的人名。
        owner_names: 主人自己的名字与别名。
        private_values: 记忆里私事断言的值（关系、生日、住址、电话、邮箱、健康……）。
    """

    owner_text: str
    known_people: Collection[str]
    owner_names: Collection[str] = ()
    private_values: Collection[str] = ()


@dataclass(frozen=True)
class ScrubResult:
    """清洗结果：删空为 ``""``；每删一处记一个原因，不记删掉的词。"""

    query: str
    removed: tuple[ScrubReason, ...]


def _fold(text: str) -> str:
    """归一成只剩字母与数字的小写串（同 ``said_in``：NFKC、去空白标点与符号）。"""
    folded = unicodedata.normalize("NFKC", text).casefold()
    return "".join(ch for ch in folded if unicodedata.category(ch)[0] in "LN")


def _said(value: str, owner_text: str) -> bool:
    """``value`` 是否出现在原话里（归一后比较）。"""
    wanted = _fold(value)
    return bool(wanted) and wanted in _fold(owner_text)


def _asked_for(word: str, owner_text: str) -> bool:
    """私事词是否出现在原话「查」字之后 ``ASK_WINDOW`` 个字以内（主人就是要查这个）。"""
    text = _fold(owner_text)
    start = text.find(word)
    while start >= 0:
        if any(text[i] == "查" for i in range(max(0, start - ASK_WINDOW), start)):
            return True
        start = text.find(word, start + 1)
    return False


def _drop(text: str, word: str, reason: ScrubReason,
          removed: list[ScrubReason]) -> str:
    """删掉 ``word`` 的每一处，每处记一个原因。"""
    hits = text.count(word)
    if hits:
        removed.extend([reason] * hits)
        text = text.replace(word, " ")
    return text


def _drop_contacts(text: str, owner_text: str, removed: list[ScrubReason]) -> str:
    """联系方式一律删，除非这一串逐字在原话里。"""
    for pattern in _CONTACTS:
        for hit in pattern.findall(text):
            if hit in owner_text:
                continue
            text = _drop(text, hit, "contact", removed)
    return text


def _finish(text: str) -> str:
    """压空白、截到 ``MAX_QUERY`` 字；去掉标点后不足 2 个字交回空串。"""
    joined = " ".join(text.split())[:MAX_QUERY].strip()
    return joined if len(_fold(joined)) >= 2 else ""


def scrub(query: str, policy: ScrubPolicy) -> ScrubResult:
    """按设计稿第 5.5 节六条规则清洗一条搜索词。"""
    removed: list[ScrubReason] = []
    owner = policy.owner_text
    text = _drop_contacts(query, owner, removed)
    # 人名同 scrub_query：原话里逐字出现才留，先删长的
    for name in sorted({n for n in policy.known_people if n}, key=len, reverse=True):
        if name not in owner:
            text = _drop(text, name, "person_not_said", removed)
    for name in sorted({n for n in policy.owner_names if n}, key=len, reverse=True):
        if not _said(name, owner):
            text = _drop(text, name, "owner_name", removed)
    for word in sorted(PRIVATE_WORDS, key=len, reverse=True):
        if not _asked_for(word, owner):
            text = _drop(text, word, "private_topic", removed)
    for value in sorted({v for v in policy.private_values if v.strip()}, key=len, reverse=True):
        if not _said(value, owner):
            text = _drop(text, value.strip(), "private_value", removed)
    return ScrubResult(_finish(text), tuple(removed))
