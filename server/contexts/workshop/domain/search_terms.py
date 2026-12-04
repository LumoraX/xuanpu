"""匠人搜索词：人名清洗与形状限制（纯领域）。

``scrub_query`` 与 ``steward/domain/search_terms.py::scrub_query`` 同一口径；工坊不能跨上下文 import
管家的领域层（理由同 ``domain/labels.py``），故另写一份，测试断言两份对同一组输入结果相同。
``query_problem`` 防匠人把数据夹带进查询：网址、裸域名、邮箱、连续 7 位以上数字（数字之间的空格、连字符、
点不算断开；四位年份不算）都不让发。人名清洗是精确子串匹配，空格拆名、拼音、繁体绕得过（已知限制，收方是固定
的搜索服务）。
"""

from __future__ import annotations

import re
from typing import TYPE_CHECKING

if TYPE_CHECKING:
    from collections.abc import Collection

MAX_QUERY_CHARS = 200
"""一次查询至多多少字。"""

_URL = re.compile(r"(?i)(?:[a-z][a-z0-9+.-]*://|www\.)")
_DOMAIN = re.compile(r"(?i)(?<![\w.-])[a-z0-9-]+(?:\.[a-z0-9-]+)*\.[a-z]{2,}(?:[/:?#]|(?![\w.-]))")
_EMAIL = re.compile(r"[^\s@]+@[^\s@]+\.[^\s@]+")
_YEAR = re.compile(r"(?<!\d)(?:19|20)\d\d(?!\d)")
_JOINER = re.compile(r"(?<=\d)[\s\-.]+(?=\d)")
_DIGITS = re.compile(r"\d{7,}")


def scrub_query(query: str, *, owner_text: str, known_people: Collection[str]) -> str:
    """删掉出现在查询里、却没出现在主人原话里的已知人名，压空白；删空返回空串。"""
    cleaned = query
    # 先删长名，避免短名是长名子串时留下残片
    for name in sorted(known_people, key=len, reverse=True):
        if name and name in cleaned and name not in owner_text:
            cleaned = cleaned.replace(name, " ")
    return " ".join(cleaned.split())


def query_problem(query: str) -> str | None:
    """查询的形状不合规就交回一句原因（给匠人看）；合规交回 ``None``。"""
    text = query.strip()
    if not text:
        return "搜索词是空的"
    if len(text) > MAX_QUERY_CHARS:
        return f"搜索词超过 {MAX_QUERY_CHARS} 字"
    if _URL.search(text) or _DOMAIN.search(text):
        return "搜索词里不能有网址或域名"
    if _EMAIL.search(text):
        return "搜索词里不能有邮箱"
    if _DIGITS.search(_JOINER.sub("", _YEAR.sub("年", text))):
        return "搜索词里不能有连续 7 位以上的数字"
    return None
