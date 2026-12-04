"""名字匹配器与关键词切分（N5 设计稿 5.3 第 3 条、5.6 第 1 条），纯函数，不碰 IO。

名字匹配：在一段文字里找出现了哪些已知名字（实体名、别名、名字节点名）。能拿来匹配的名字：
规范化后中文至少 2 个字、不含中文的至少 3 个拉丁字母；不在常用称谓表里。每段文字至多认出
``MAX_MENTIONS`` 个，按在文字里出现的先后。

关键词：把一句话切成至多 8 个检索词——中文按连续汉字段，先去掉时间、语气与虚词，长段取 2–4 字的
片段；拉丁词至少 3 个字母；停用词不要。
"""

from __future__ import annotations

import re
from dataclasses import dataclass
from typing import TYPE_CHECKING

from server.contexts.memory.domain.names import normalize

if TYPE_CHECKING:
    from collections.abc import Iterable

__all__ = ["MAX_KEYWORDS", "MAX_MENTIONS", "TITLES", "NameMatcher", "eligible_name", "keywords"]

MAX_MENTIONS = 10
"""一段文字至多认出几个名字（一条断言至多几条提及边）。"""
MAX_KEYWORDS = 8
"""一句话至多切出几个检索词。"""

TITLES = frozenset({
    "老板", "领导", "客户", "老师", "同事", "朋友", "先生", "女士", "经理", "总监",
    "主任", "老总", "师傅", "医生", "律师", "同学", "家人", "孩子", "爸爸", "妈妈",
    "老婆", "老公", "对方", "大家", "公司", "我们", "你们", "他们", "自己", "这边",
})
"""常用称谓与泛称（30 个）：它们不当名字用，免得「客户」把所有提到客户的话连成一团。"""

_CJK = re.compile(r"[㐀-鿿]")
_LATIN = re.compile(r"[a-z]")
_CJK_RUN = re.compile(r"[㐀-鿿]+")
_LATIN_WORD = re.compile(r"[a-z][a-z0-9]{2,}")

_STOP_PHRASES = (
    "明天", "今天", "后天", "昨天", "前天", "上午", "下午", "晚上", "早上", "中午", "傍晚",
    "下周", "上周", "本周", "这周", "下个月", "上个月", "提醒", "帮我", "一下", "我们", "你们",
    "他们", "什么", "怎么", "时候", "可以", "需要", "一起", "已经", "还是", "但是", "因为",
    "所以", "如果", "然后", "这个", "那个", "一个", "记得", "安排", "聊聊", "看看",
)
"""先整词去掉的时间、请求与虚词短语。"""
_STOP_CHARS = frozenset("的了和跟与在是见给把被吗呢吧啊我你他她它也都就还又再请让说要约去来")
"""切段用的单字虚词。"""
_TIME = re.compile(r"[一二三四五六七八九十两0-9]+[点号月日时分]")
_LATIN_STOP = frozenset({"the", "and", "for", "with", "from", "that", "this", "about",
                         "meet", "tomorrow", "today", "next", "week", "remind"})


def eligible_name(name: str) -> bool:
    """这个名字能不能拿来匹配：中文至少 2 个字、否则至少 3 个拉丁字母，且不是常用称谓。"""
    key = normalize(name)
    if not key or key in TITLES:
        return False
    cjk = len(_CJK.findall(key))
    if cjk:
        return cjk >= 2
    return len(_LATIN.findall(key)) >= 3


@dataclass(frozen=True)
class _Entry:
    """一个可匹配的名字与它指向的节点。"""

    key: str
    node_id: str


class NameMatcher:
    """名字 → 节点 id 的匹配器；同一节点可以有几个名字（名字与别名）。"""

    def __init__(self, names: Iterable[tuple[str, str]]) -> None:
        """``names`` 是（名字，节点 id）对；不合格的名字直接不收。"""
        entries = {(normalize(n), node) for n, node in names if eligible_name(n)}
        # 长名字先试：「启明资本」与「启明」同时在时两个都认，但顺序稳定
        self._entries = sorted((_Entry(k, node) for k, node in entries),
                               key=lambda e: (-len(e.key), e.key, e.node_id))

    def find(self, text: str, *, exclude: Iterable[str] = (),
             limit: int = MAX_MENTIONS) -> list[str]:
        """``text`` 里出现的名字指向的节点 id，按首次出现的位置、去重，至多 ``limit`` 个。"""
        skip = set(exclude)
        folded = normalize(text)
        found: dict[str, int] = {}
        for entry in self._entries:
            if entry.node_id in skip:
                continue
            pos = folded.find(entry.key)
            if pos >= 0 and pos < found.get(entry.node_id, len(folded) + 1):
                found[entry.node_id] = pos
        ordered = sorted(found, key=lambda node: (found[node], node))
        return ordered[:limit]


def _segments(run: str) -> list[str]:
    """一段连续汉字去掉停用短语与时间、按单字虚词切开。"""
    for phrase in _STOP_PHRASES:
        run = run.replace(phrase, " ")
    run = _TIME.sub(" ", run)
    out: list[str] = []
    buf = ""
    for ch in run:
        if ch == " " or ch in _STOP_CHARS:
            if buf:
                out.append(buf)
            buf = ""
        else:
            buf += ch
    if buf:
        out.append(buf)
    return [s for s in out if len(s) >= 2]


def _pieces(segment: str) -> list[str]:
    """一个汉字段的检索片段：2–4 字的原样，4 字的另取两半，更长的按 2 字切。"""
    if len(segment) <= 3:
        return [segment]
    if len(segment) == 4:
        return [segment, segment[:2], segment[2:]]
    return [segment[i:i + 2] for i in range(0, len(segment) - 1, 2)]


def keywords(text: str, *, limit: int = MAX_KEYWORDS) -> list[str]:
    """把一句话切成至多 ``limit`` 个检索词，按出现先后、去重；称谓不要。"""
    folded = normalize(text)
    out: list[str] = []
    for run in _CJK_RUN.findall(folded):
        for segment in _segments(run):
            out.extend(p for p in _pieces(segment) if p not in TITLES)
    out.extend(w for w in _LATIN_WORD.findall(folded) if w not in _LATIN_STOP)
    return list(dict.fromkeys(out))[:limit]
