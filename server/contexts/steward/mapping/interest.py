"""人与人之间的隐性利害（N5 设计稿 5.9 ①）：词表与判定（纯函数）。

两个人在关系版图上相遇（路长 ≤ 4），路上有对立的关系谓词，或有断言的值命中利害词表，就是一处利害。
词表固定 16 个词；候选只在本轮提到这两个人时出（过度主动率由反面场景量，J2 再定要不要收窄）。
"""

from __future__ import annotations

from typing import TYPE_CHECKING

if TYPE_CHECKING:
    from collections.abc import Iterable

    from server.contexts.memory.api import Assertion

__all__ = ["ADVERSARIAL", "INTEREST_WORDS", "interest_evidence"]

INTEREST_WORDS = ("官司", "诉讼", "起诉", "仲裁", "纠纷", "竞争对手", "对手", "闹翻", "不和",
                  "翻脸", "欠款", "债务", "投诉", "举报", "离婚", "分手")
"""利害词表（16 个）。"""
ADVERSARIAL = frozenset({"rel.competitor", "rel.rival", "rel.litigant", "rel.ex_partner"})
"""对立的关系谓词（与记忆谓词表的 ``ADVERSARIAL_RELATIONS`` 相同，管家侧不 import 记忆内部）。"""


def interest_evidence(assertions: Iterable[Assertion]) -> Assertion | None:
    """路上的断言里第一条说明利害的：对立关系，或值里有利害词。"""
    for a in assertions:
        if a.predicate in ADVERSARIAL or any(w in a.value for w in INTEREST_WORDS):
            return a
    return None
