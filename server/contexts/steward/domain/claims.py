"""出处核对：管家说的每个事实都要有已知断言作依据，否则改标「待核实」。"""

from __future__ import annotations

import logging
import re
from dataclasses import dataclass, replace
from typing import TYPE_CHECKING, Literal

if TYPE_CHECKING:
    from collections.abc import Collection

_log = logging.getLogger(__name__)

ClaimKind = Literal["fact", "pending", "inference"]

_PENDING_MARK = "（待核实）"
_INFER_PREFIX = "我推测"
_SENTENCE_END = "。！？!?.；;\n"


@dataclass(frozen=True)
class Claim:
    """回复里的一句主张：事实（须有断言 id）、待核实或推测。"""

    text: str
    kind: ClaimKind
    assertion_id: str | None = None


@dataclass(frozen=True)
class ButlerReply:
    """管家的一份回复：文字，加上它对文字里各主张的标注。"""

    text: str
    claims: tuple[Claim, ...] = ()


def _pattern(claim_text: str) -> re.Pattern[str] | None:
    """把 claim 文字里的连续空白当作一个空白，造出能在原文里逐字找的正则。"""
    words = claim_text.split()
    if not words:
        return None
    return re.compile(r"\s+".join(re.escape(w) for w in words))


def _mark_pending(text: str, start: int, end: int) -> str:
    """在主张所在那句话的句末标点之前插入待核实标记。

    主张自己以标点结尾时，标记插在它自己的结尾标点前；否则插在其后第一个句末标点前。
    """
    pos = end
    while pos > start and text[pos - 1] in _SENTENCE_END:
        pos -= 1
    if pos == end:
        while pos < len(text) and text[pos] not in _SENTENCE_END:
            pos += 1
    if text[:pos].endswith(_PENDING_MARK):
        return text
    return text[:pos] + _PENDING_MARK + text[pos:]


def _mark_inference(text: str, start: int) -> str:
    """在 ``start`` 处插入「我推测」；前面已经有就不重复。"""
    if text[max(0, start - len(_INFER_PREFIX)):start] == _INFER_PREFIX:
        return text
    return text[:start] + _INFER_PREFIX + text[start:]


def verify_claims(reply: ButlerReply, known: Collection[str]) -> ButlerReply:
    """核对回复里的主张。

    文字里找不到的主张丢掉（记 DEBUG）；``fact`` 没有断言 id 或 id 不在 ``known`` 里改成
    ``pending``，并在那句话的句末标点前插入「（待核实）」；``inference`` 在前面补「我推测」。
    """
    text = reply.text
    kept: list[Claim] = []
    for claim in reply.claims:
        pattern = _pattern(claim.text)
        match = pattern.search(text) if pattern else None
        if match is None:
            _log.debug("丢弃找不到原文的主张：%r", claim.text)
            continue
        if claim.kind == "fact" and (claim.assertion_id is None or claim.assertion_id not in known):
            claim = replace(claim, kind="pending")
        if claim.kind == "pending":
            text = _mark_pending(text, match.start(), match.end())
        elif claim.kind == "inference":
            text = _mark_inference(text, match.start())
        kept.append(claim)
    return ButlerReply(text, tuple(kept))
