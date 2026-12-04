"""「主人说的」的纯规则（W3-0 契约稿第 3.4 节第 3 条第 4–7 款；开工前评审 R1、R2）。

**取舍：白名单句形 + 守卫（比契约稿更严）。** 两轮安全评审发现按契约规则拼片段、
再用黑名单守卫挡反例，总有补不完的绕过；协调者裁定改成白名单句形（``owner_words_forms.py``）：
交代发送只认「跟老张说一声 + 正文」「告诉老张：正文」这类交代句，
正文须与交代句里紧跟称呼的**连续一段**逐字相等；只带答复只认
「老周那个会我去」「回老周可以」这类答复句；为契约 q5 只保留一种「回应问题式」拼接。契约的拼接、
否定、交代规则与守卫（``owner_words_guards.py``）仍照查，作为额外一层。代价是部分合规说法核不上、
落到 R12（主人点一下就发），例如「告诉老张我晚十分钟到」（中文称呼后紧跟正文）、「我晚十分钟到，
跟老张说一声」（正文在交代之前）、「跟老张说一声我晚十分钟到，三点见」（逗号不切，正文要整段）、
「let Bob know I'm late」、发给两个人的一句话、「老周的会，行」、之后主人又说过任何话的；
第三轮复评后又加：交代句前后多一句话的（「今天好累。跟老张说……」）、正文与原话只差标点或空格的
（「35万」对「3.5万」）、正文以数字紧挨「说」开头的（「跟老张说9:30到」，契约拼接的接缝守卫挡下；
「跟老张说：9:30到」核得过）。

管家声称一条对外动作是「主人说的」，命令总线经 ``OwnerWords.vouch`` 用这里的规则核对：

- ``fold``：与 ``domain/intent.py::said_in`` 同样的归一（NFKC、不分大小写、只留字母与数字），
  同时记下每个字在原文里的下标（自己写，不 import 私有函数）；
- ``compose``：正文每段都要由主人原话的片段**按原顺序**拼成（每段至少 2 个字），只许另加对方的称呼；
- ``dropped_negation``：拼接时丢掉的字里不得有否定、阻止的说法（词表 ``NEGATIONS``）；
- ``addressed``：主人确实交代了发给这个对方（前置、动宾、代词、英文四种说法，``ADDRESS_*``），
  且说法前 6 个字（同一分句）里没有否定；
- ``reply_class``：回复邀请的说法归 ``accepted``、``declined``、``tentative`` 之一，
  判不准交回 None；
- ``fresh``：消息在 24 小时以内。

判不准一律不核（交回假或 None），不猜：降级成管家拟的、主人一点就发。

否定、交代与回复说法的匹配在「平文」上做（``owner_words_text.plain``：不去标点，去零宽字符与组合
附加符，归一弯引号、同形字与词表里的繁体字），只让词表认得出更多写法，不放宽片段拼接（``fold``
不做这些）。

比契约稿更保守的几处（都只会让结论变成「判不准」，不会让核不上的核过）：

- 删字改意（``dropped_meaning``）：拼接的接缝处（原文里紧挨着、一边用到一边丢掉的两个字），丢掉的是
  单字否定（「不、没、未、非、无、莫……」，契约稿不把单字「不」放进 ``NEGATIONS``，
  但「周四不可以」删成「周四可以」正是反话）或问句语气（「吗、呢」），或任一边是数字（「五十分钟」删成「十分钟」、
  「下午三点」删成「三点」），或两边都是英文字母（截断一个词：「sixteen」删成「six」、「can't」删成
  「can」）——都不核；
- 否定词另认英文 ``no``、``cannot``、``nor``、``without`` 与以 ``n't`` 结尾的词
  （``EXTRA_NEGATIONS_EN``）；
- 交代说法里称呼与「说」之间、动词与称呼之间夹着否定（「跟老张别说」「我跟老张，不说」）也算有否定；
- 英文称呼按词边界认（``Bob`` 不认 ``Bobby``）；
- ``reply_class``：问句（含 ``?``、「吗」，或「去不去」「行不行」这种正反问）判不准；
  命中的词后面紧跟「不」「没」（「接受不了」「去没去」）判不准；同一分句里命中词前面另有不紧挨的否定（窗口取整个分句，
  包含契约稿的 4 个字、3 个词）判不准；习语「no problem」「no worries」判不准，「not sure」归
  ``tentative``（否则会被「no」「sure」翻成相反的类）；
- 安全评审后的收紧（``owner_words_guards.py``）：整条消息有条件、问句、已做、引号转述、玩笑、
  自我更正的判不准；回复有转折、反悔、反讽、骂词的判不准，单字「去」「行」「可以」要独立成分句；
  删掉人称代词主语的判不准；称呼按边界认（「老板娘」不是「老板」，``Bob's`` 不是 ``Bob``），代词
  不认「他们、其他、他人」，交代的空档与代词回指范围里夹着别的称谓判不准；只带答复时称呼与回复要在
  同一分句、有回应的说法，称呼后紧跟「说、问」是转述；正文去掉称呼后要有内容。
"""

from __future__ import annotations

import unicodedata
from datetime import timedelta
from typing import TYPE_CHECKING, cast

from server.contexts.steward.domain.owner_words_forms import body_of, content_body, reply_text
from server.contexts.steward.domain.owner_words_guards import (
    LONE_WORDS,
    lone_ok,
    message_unclear,
    pronoun_subject_dropped,
    reply_unclear,
    trailing_negation,
)
from server.contexts.steward.domain.owner_words_text import (
    A_NOT_A,
    ADDRESS_BEFORE,
    ADDRESS_CLAUSE_END,
    ADDRESS_EN,
    ADDRESS_EN_PRONOUNS,
    ADDRESS_PRONOUNS,
    ADDRESS_SAY,
    ADDRESS_VERBS,
    ASCII_WORD,
    EXTRA_NEGATIONS_EN,
    EXTRA_REPLY_NEGATORS,
    LET_KNOW_WORDS,
    NEG_CHARS,
    NEGATION_LOOKBACK,
    NEGATIONS,
    NEGATIONS_EN,
    NEGATIONS_ZH,
    NT_WORD,
    NUMERAL_CHARS,
    PRONOUN_SPAN,
    QUESTION_CHARS,
    REPLY_CLAUSE_END,
    REPLY_IDIOMS,
    REPLY_NEAR,
    REPLY_NEAR_WORDS,
    REPLY_NEGATORS,
    REPLY_WORDS,
    SAY_GAP,
    T2S,
    VERB_GAP,
    XING_AFTER,
    ReplyClass,
    find,
    fold,
    is_ascii_word,
    name_at,
    name_spans,
    plain,
    pronoun_at,
    title_like,
)

if TYPE_CHECKING:
    from collections.abc import Sequence
    from datetime import datetime

__all__ = [
    "ADDRESS_BEFORE", "ADDRESS_EN", "ADDRESS_EN_PRONOUNS", "ADDRESS_PRONOUNS", "ADDRESS_SAY",
    "ADDRESS_VERBS", "FRESH_FOR", "LET_KNOW_WORDS", "MIN_FRAGMENT", "NEGATIONS", "NEGATIONS_EN",
    "NEGATIONS_ZH", "NEGATION_LOOKBACK", "PRONOUN_SPAN", "REPLY_IDIOMS", "REPLY_NEAR",
    "REPLY_NEAR_WORDS", "REPLY_NEGATORS", "REPLY_WORDS", "SAY_GAP", "VERB_GAP", "ReplyClass",
    "addressed", "compose", "dropped_meaning", "dropped_negation", "fold", "fresh", "reply_class",
    "says",
]

MIN_FRAGMENT = 2
"""拼正文用的片段至少几个字（归一后）。"""
FRESH_FOR = timedelta(hours=24)
"""主人的话多久以内算数。"""

def _negation_spans(text: str) -> list[tuple[int, int]]:
    """平文里全部否定词的位置（契约稿的词表，加上更保守多认的英文否定）。"""
    spans = [span for word in (*NEGATIONS, *EXTRA_NEGATIONS_EN) for span in find(text, word)]
    spans.extend(m.span() for m in NT_WORD.finditer(text))
    return spans


# ---- 拼接 ----


def _longest(content: str, p: int, said: str, cursor: int) -> tuple[int, int] | None:
    """``content[p:]`` 开头、在 ``said[cursor:]`` 里能对上的最长片段（≥ 2 字，一样长取最靠前）。

    能对上的前缀长度有单调性（长的对得上，短的一定对得上），所以二分找最长。
    """
    lo, hi = MIN_FRAGMENT, min(len(content) - p, len(said) - cursor)
    best: tuple[int, int] | None = None
    while lo <= hi:
        mid = (lo + hi) // 2
        at = said.find(content[p:p + mid], cursor)
        if at >= 0:
            best, lo = (at, mid), mid + 1
        else:
            hi = mid - 1
    return best


def compose(content: str, said: str, *,
            extras: Sequence[str]) -> tuple[tuple[int, int], ...] | None:
    """正文能否由主人原话的片段按原顺序拼成；能就交回用到的片段在原文里的区间。

    从左到右：在上一个片段结束之后找最长片段，找到就移游标；找不到再看这里是不是 ``extras``
    里的称呼（可以出现在任何位置，不移游标）；都不行交回 None。正文归一后为空也交回 None。
    """
    wanted, _ = fold(content)
    source, positions = fold(said)
    if not wanted:
        return None
    names = sorted({fold(e)[0] for e in extras} - {""}, key=len, reverse=True)
    used: list[tuple[int, int]] = []
    p = cursor = 0
    while p < len(wanted):
        hit = _longest(wanted, p, source, cursor)
        if hit is not None:
            at, size = hit
            used.append((positions[at], positions[at + size - 1] + 1))
            cursor, p = at + size, p + size
            continue
        name = next((n for n in names if wanted.startswith(n, p)), None)
        if name is None:
            return None
        p += len(name)
    return tuple(used)


def dropped_negation(said: str, used: Sequence[tuple[int, int]]) -> bool:
    """原话里没被片段用到的字上，是否落着否定词（哪怕只有一部分）。"""
    covered = {i for a, b in used for i in range(a, b)}
    text, positions = plain(said)
    for start, end in _negation_spans(text):
        for i in range(start, end):
            if unicodedata.category(text[i])[0] in "LN" and positions[i] not in covered:
                return True
    return False


def _is_numeral(ch: str) -> bool:
    """数字：Unicode 数字类字符或中文数字。"""
    return unicodedata.category(ch)[0] == "N" or ch in NUMERAL_CHARS


def _bad_seam(dropped: str, kept: str) -> bool:
    """一处接缝（丢掉的字紧挨着用到的字）是否可能改了意思。"""
    return (_is_numeral(dropped) or _is_numeral(kept) or dropped in NEG_CHARS
            or dropped in QUESTION_CHARS or (is_ascii_word(dropped) and is_ascii_word(kept)))


def dropped_meaning(said: str, used: Sequence[tuple[int, int]]) -> bool:
    """比契约稿更保守的一条：拼接的接缝处丢掉的字会不会改了意思（见模块说明）。

    接缝是原文里紧挨着（中间只隔组合附加符）的两个字母或数字，一个被片段用到、一个没有。
    """
    covered = {i for a, b in used for i in range(a, b)}
    folded, positions = fold(said)
    for k in range(len(folded) - 1):
        a, b = positions[k], positions[k + 1]
        if a == b or any(not unicodedata.category(ch).startswith("M") for ch in said[a + 1:b]):
            continue
        if (a in covered) == (b in covered):
            continue
        dropped, kept = (folded[k], folded[k + 1]) if b in covered else (folded[k + 1], folded[k])
        if _bad_seam(dropped.translate(T2S), kept):
            return True
    return False


# ---- 交代发送 ----


def _clause_start(text: str, i: int) -> int:
    """``i`` 所在分句的开头（不跨过句末标点）。"""
    j = i
    while j > 0 and text[j - 1] not in ADDRESS_CLAUSE_END:
        j -= 1
    return j


def _clear(text: str, negations: Sequence[tuple[int, int]], start: int,
           gaps: Sequence[tuple[int, int]]) -> bool:
    """说法开头前 6 个字（同一分句）与说法内部的空隙里都没有否定词。"""
    zones = [(max(_clause_start(text, start), start - NEGATION_LOOKBACK), start), *gaps]
    return not any(ns < z_end and z_start < ne
                   for ns, ne in negations for z_start, z_end in zones if z_start < z_end)


class _Text:
    """一条原话的平文，与它上面的称呼、代词、否定位置（``addressed`` 用）。"""

    def __init__(self, said: str, name: str, others: Sequence[str]) -> None:
        """算一次平文与各处位置。"""
        self.plain = plain(said)[0]
        self.name = plain(name)[0].strip()
        self.mentions = name_spans(self.plain, self.name) if self.name else []
        other_names = {plain(o)[0].strip() for o in others} - {"", self.name}
        self.other_mentions = [s for o in other_names for s in name_spans(self.plain, o)]
        self.negations = _negation_spans(self.plain)

    def crowded(self, start: int, end: int) -> bool:
        """``[start, end)`` 里夹着别的对方的称呼、或像称谓的东西（安全评审 10、11）。"""
        return title_like(self.plain[start:end]) or any(
            start <= os < end for os, _ in self.other_mentions)

    def pronoun_ok(self, i: int) -> bool:
        """``i`` 处的代词指得回称呼：在某次称呼末尾之后 16 个字以内，中间没有别的对方或称谓。"""
        return any(me <= i and i - me <= PRONOUN_SPAN and not self.crowded(me, i)
                   for _, me in self.mentions)

    def target_at(self, i: int, pronouns: Sequence[str]) -> int | None:
        """``i`` 处是称呼本人（或指得回称呼的代词）就交回它的末尾。"""
        if self.name and name_at(self.plain, i, self.name):
            return i + len(self.name)
        for word in pronouns:
            if pronoun_at(self.plain, i, word) and self.pronoun_ok(i):
                return i + len(word)
        return None


def _before_form(t: _Text) -> bool:
    """前置式：「跟、和、给……」紧挨在称呼（或代词）前，之后 4 个字以内有「说、讲、回……」。"""
    for i, ch in enumerate(t.plain):
        if ch not in ADDRESS_BEFORE:
            continue
        end = t.target_at(i + 1, ADDRESS_PRONOUNS)
        if end is None:
            continue
        for k in range(end, min(end + SAY_GAP, len(t.plain)) + 1):
            if any(t.plain.startswith(w, k) for w in ADDRESS_SAY) and not t.crowded(end, k) \
                    and _clear(t.plain, t.negations, i, [(end, k + 1)]):
                return True
    return False


def _verb_form(t: _Text) -> bool:
    """动宾式：「告诉、通知、回……」之后 2 个字以内是称呼（或代词），中间不夹别的称谓。"""
    for verb in ADDRESS_VERBS:
        for vs, ve in find(t.plain, verb):
            for k in range(ve, min(ve + VERB_GAP, len(t.plain)) + 1):
                if t.target_at(k, ADDRESS_PRONOUNS) is not None and not t.crowded(ve, k) \
                        and _clear(t.plain, t.negations, vs, [(ve, k)]):
                    return True
    return False


def _english_form(t: _Text) -> bool:
    """英文式：``tell Bob``、``reply to him``……；``let Bob … know``。"""
    for verb in ADDRESS_EN:
        for vs, ve in find(t.plain, verb):
            if t.plain[ve:ve + 1] == " " and t.target_at(ve + 1, ADDRESS_EN_PRONOUNS) is not None \
                    and _clear(t.plain, t.negations, vs, []):
                return True
    for ls, le in find(t.plain, "let"):
        end = t.target_at(le + 1, ADDRESS_EN_PRONOUNS) if t.plain[le:le + 1] == " " else None
        if end is None:
            continue
        if "know" in ASCII_WORD.findall(t.plain[end:])[:LET_KNOW_WORDS] \
                and _clear(t.plain, t.negations, ls, []):
            return True
    return False


def addressed(said: str, name: str, *, others: Sequence[str]) -> bool:
    """主人是否交代了发给 ``name``：四种说法之一成立，且说法前 6 个字（同一分句）没有否定。

    ``others`` 是这次动作别的对方的称呼：代词与它的称呼之间隔着它们就不算指回来。称呼按边界认
    （「老板娘」不算「老板」，``Bob's`` 不算 ``Bob``），代词不认「他们、其他、他人」。
    """
    t = _Text(said, name, others)
    if not t.mentions:
        return False
    return _before_form(t) or _verb_form(t) or _english_form(t)


# ---- 回复邀请 ----


def _reply_table() -> tuple[tuple[str, ReplyClass | None], ...]:
    """回复说法与习语，按长度从长到短。"""
    pairs: list[tuple[str, ReplyClass | None]] = [
        (w, cast("ReplyClass", cls)) for cls, words in REPLY_WORDS.items() for w in words
    ]
    pairs.extend(REPLY_IDIOMS.items())
    return tuple(sorted(pairs, key=lambda pair: len(pair[0]), reverse=True))


_REPLY_TABLE = _reply_table()
_NEGATORS = tuple(sorted((*REPLY_NEGATORS, *EXTRA_REPLY_NEGATORS), key=len, reverse=True))


def _xing_ok(text: str, i: int) -> bool:
    """「行」只在独立成句或句末才算：前面是句首、标点或空白，后面是句末、标点（可隔「吧啊呀的」）。"""
    if i > 0 and text[i - 1] not in REPLY_CLAUSE_END and text[i - 1] != " ":
        return False
    j = i + 1
    if j < len(text) and text[j] in XING_AFTER:
        j += 1
    return j == len(text) or text[j] in REPLY_CLAUSE_END


_Hit = tuple[int, int, "ReplyClass | None"]
"""一个命中的回复说法：（起点，终点，类；None 是判不准）。"""


def _take(text: str, taken: list[bool],
          table: Sequence[tuple[str, ReplyClass | None]]) -> list[_Hit]:
    """按表的顺序（长词在前）认出词，认过的字不再参与；交回（起点，终点，类）。"""
    hits: list[_Hit] = []
    for word, cls in table:
        for start, end in find(text, word):
            if any(taken[start:end]) or (word == "行" and not _xing_ok(text, start)):
                continue
            taken[start:end] = [True] * (end - start)
            hits.append((start, end, cls))
    return hits


def _flip(cls: ReplyClass | None) -> ReplyClass | None:
    """紧挨的否定：接受 → 谢绝；谢绝再否定（「I won't decline」）、待定与判不准都是判不准。

    契约稿写的是谢绝翻成接受；双重否定判不准更保守（复评）。
    """
    if cls == "accepted":
        return "declined"
    return None


def _judge(text: str, hit: _Hit, negators: Sequence[tuple[int, int]]) -> ReplyClass | None:
    """一个命中词带上否定之后的类；判不准交回 None。"""
    start, end, cls = hit
    if end < len(text) and text[end] in "不没":
        return None
    if text[start:end] in LONE_WORDS and not lone_ok(text, start, end, _NEGATORS):
        return None
    before = [(ns, ne) for ns, ne in negators
              if ne <= start and not any(c in REPLY_CLAUSE_END for c in text[ne:start])]
    if not before:
        return cls
    adjacent = [n for n in before if text[n[1]:start] in ("", " ")]
    if len(before) == 1 and adjacent:
        return _flip(cls)
    return None


def _is_question(text: str) -> bool:
    """问句：带问号、「吗」，或「去不去」这种正反问。"""
    return "?" in text or "吗" in text or A_NOT_A.search(text) is not None


def reply_class(said: str) -> ReplyClass | None:
    """回复邀请的说法归哪一类；恰好一类且没有判不准才交回那一类，否则 None。"""
    text, _ = plain(said)
    if not text or _is_question(text) or reply_unclear(text):
        return None
    taken = [False] * len(text)
    hits = _take(text, taken, _REPLY_TABLE)
    if trailing_negation(text, taken):
        return None
    negators = [(s, e) for s, e, _ in _take(text, taken, [(n, None) for n in _NEGATORS])]
    classes: set[ReplyClass | None] = {_judge(text, hit, negators) for hit in hits}
    if len(classes) != 1 or None in classes:
        return None
    return classes.pop()


def fresh(at: datetime, now: datetime) -> bool:
    """消息时间在 ``now`` 之前 24 小时以内（含边界），不在将来。"""
    return now - FRESH_FOR <= at <= now


def _content_ok(said: str, names: Sequence[str], content: Sequence[str]) -> bool:
    """第 4–6 款：每段拼得出、没丢否定、没删字改意、没删主语。

    另要去掉称呼后还有内容，且交代了每个对方。
    """
    rest = fold("".join(content))[0]
    for name in names:
        wanted = fold(name)[0]
        rest = rest.replace(wanted, "") if wanted else rest
    if not rest:
        return False
    for segment in content:
        used = compose(segment, said, extras=names)
        if used is None or dropped_negation(said, used) or dropped_meaning(said, used) \
                or pronoun_subject_dropped(said, used):
            return False
    return all(addressed(said, name, others=[o for o in names if o != name]) for name in names)


def _matches(body: str, name: str, content: Sequence[str]) -> bool:
    """正文每段去掉开头称呼与分隔、末尾句末标点后，要么为空（主题只是称呼），要么与句形里的正文
    逐字相等（``exact``：只做 NFKC、不分大小写、空白压一）；至少一段有内容。"""
    seen = False
    for segment in content:
        text = body_of(segment, name)
        if not text:
            continue
        if text != body:
            return False
        seen = True
    return seen


def _reply_ok(said: str, names: Sequence[str], reply: ReplyClass) -> bool:
    """只带答复：每个对方都有一句白名单答复句，且只在那一段上按契约规则判出 ``reply``。"""
    for name in names:
        text = reply_text(said, name)
        if text is None or reply_class(text) != reply:
            return False
    return True


def says(said: str, *, names: Sequence[str], content: Sequence[str],
         reply: ReplyClass | None) -> bool:
    """第 3 条第 4–7 款，按「白名单句形 + 守卫」核；任何一处判不准都交回假。

    整条消息有条件、问句、已做、转述、玩笑、自我更正的，一律假（``message_unclear``）。
    ``content`` 非空时：只认一个对方；契约第 4–6 款照查（``_content_ok``，额外一层），并且正文要与
    白名单交代句里的正文逐字相等（``owner_words_forms.content_body``）；带 ``reply`` 时整条消息的
    ``reply_class`` 也要对得上。只带 ``reply`` 时：每个对方都要有白名单答复句（``reply_text``）。
    """
    if not names or message_unclear(said):
        return False
    if content:
        if len(names) != 1 or not _content_ok(said, names, content):
            return False
        body = content_body(said, names[0])
        if body is None or not _matches(body, names[0], content):
            return False
        return reply is None or reply_class(said) == reply
    return reply is not None and _reply_ok(said, names, reply)
