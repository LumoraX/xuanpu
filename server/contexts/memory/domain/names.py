"""名字的规范化与中文二元组兜底打分。

两个字的中文人名（如「老张」）全文索引可能查不到：先按规范化后的名字与别名精确找，
再用 ``people/hybrid_recall`` 的中文二元组向量算余弦做兜底排序。
"""

from __future__ import annotations

import unicodedata

from server.contexts.memory.people.hybrid_recall import cosine_similarity, text_vector


def normalize(name: str) -> str:
    """规范化名字：NFKC（全角转半角）、不分大小写、去首尾空白、内部空白压成一个空格。"""
    folded = unicodedata.normalize("NFKC", name).casefold()
    return " ".join(folded.split())


def bigram_score(query: str, text: str) -> float:
    """``query`` 与 ``text`` 的相似度：中文字符二元组加英文词项的余弦，范围 ``[0, 1]``。"""
    return cosine_similarity(text_vector(normalize(query)), text_vector(normalize(text)))
