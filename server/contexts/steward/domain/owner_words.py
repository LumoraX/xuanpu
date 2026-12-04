"""「主人说的」的纯规则（W3-0 契约稿第 3.4 节第 3 条第 4–7 款；开工前评审 R1、R2）。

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

否定、交代与回复说法的匹配在「平文」上做：NFKC、不分大小写、空白压成一个空格、**不去标点**；
另外去掉零宽等格式字符，弯引号归成 ``'``，并把词表里出现的繁体字归成简体（``_T2S``）。
这几步只让词表认得出更多写法（全角、繁体、夹零宽字符的否定照样认得），不放宽片段拼接
（``fold`` 不做繁简归一）。

比契约稿更保守的几处（都只会让结论变成「判不准」，不会让核不上的核过）：

- 删字改意（``dropped_meaning``）：拼接的接缝处（原文里紧挨着、一边用到一边丢掉的两个字），丢掉的是
  单字否定（「不、没、未、非、无、莫……」，契约稿不把单字「不」放进 ``NEGATIONS``，
  但「周四不可以」删成
  「周四可以」正是反话）或问句语气（「吗、呢」），或任一边是数字（「五十分钟」删成「十分钟」、
  「下午三点」删成「三点」），或两边都是英文字母（截断一个词：「sixteen」删成「six」、「can't」删成
  「can」）——都不核；
- 否定词另认英文 ``no``、``cannot``、``nor``、``without`` 与以 ``n't`` 结尾的词
  （``_EXTRA_NEGATIONS_EN``）；
- 交代说法里称呼与「说」之间、动词与称呼之间夹着否定（「跟老张别说」「我跟老张，不说」）也算有否定；
- 英文称呼按词边界认（``Bob`` 不认 ``Bobby``）；
- ``reply_class``：问句（含 ``?``、「吗」，或「去不去」「行不行」这种正反问）判不准；
  命中的词后面紧跟
  「不」「没」（「接受不了」「去没去」）判不准；同一分句里命中词前面另有不紧挨的否定（窗口取整个分句，
  包含契约稿的 4 个字、3 个词）判不准；习语「no problem」「no worries」判不准，「not sure」归
  ``tentative``（否则会被「no」「sure」翻成相反的类）。
"""

from __future__ import annotations

import re
import unicodedata
from datetime import timedelta
from typing import TYPE_CHECKING, Literal, cast

if TYPE_CHECKING:
    from collections.abc import Mapping, Sequence
    from datetime import datetime

ReplyClass = Literal["accepted", "declined", "tentative"]

MIN_FRAGMENT = 2
"""拼正文用的片段至少几个字（归一后）。"""
FRESH_FOR = timedelta(hours=24)
"""主人的话多久以内算数。"""

NEGATIONS_ZH: tuple[str, ...] = (
    "别", "甭", "勿", "不要", "不用", "不必", "不许", "不准", "不能说", "先不", "暂时不", "不说",
    "不发", "不回", "不告诉", "算了", "取消", "等等再", "回头再",
)
"""中文否定、阻止的说法（按子串）。「不能」「不」不入表：「能不能」是问句，单字「不」误挡太多。"""
NEGATIONS_EN: tuple[str, ...] = (
    "don't", "dont", "do not", "never", "not", "no need", "hold off", "cancel", "skip",
)
"""英文否定、阻止的说法（按词边界、不分大小写）。"""
NEGATIONS: tuple[str, ...] = NEGATIONS_ZH + NEGATIONS_EN
"""否定词表（契约稿第 3.4 节第 3 条第 5 款）。"""
_EXTRA_NEGATIONS_EN: tuple[str, ...] = ("no", "cannot", "nor", "without")
"""比契约稿多认的英文否定（另有以 ``n't`` 结尾的词，见 ``_NT_WORD``）。"""
_NT_WORD = re.compile(r"(?<![a-z0-9])[a-z]+n't(?![a-z0-9])")
_NEG_CHARS = frozenset("不没沒未非无無莫别別甭勿")
"""单字否定：拼接时紧挨着用到的字被丢掉就不核（``dropped_meaning``）。"""
_QUESTION_CHARS = frozenset("吗嗎呢")
"""问句语气：同上。"""
_NUMERAL_CHARS = frozenset("零〇一二三四五六七八九十百千万萬亿億两兩半廿卅")
"""中文数字（另加 Unicode 的数字类字符）：接缝的任一边是数字就不核。"""

ADDRESS_BEFORE: tuple[str, ...] = ("跟", "和", "给", "对", "同", "向")
"""前置式：紧挨在称呼前的介词。"""
ADDRESS_SAY: tuple[str, ...] = ("说", "讲", "回", "答复", "发", "打招呼", "带句话")
"""前置式：称呼之后 ``SAY_GAP`` 个字以内的「说」。"""
ADDRESS_VERBS: tuple[str, ...] = (
    "告诉", "通知", "转告", "提醒", "知会", "回复", "答复", "回", "问", "发给", "回给",
)
"""动宾式：之后 ``VERB_GAP`` 个字以内是称呼的动词。"""
ADDRESS_PRONOUNS: tuple[str, ...] = ("他", "她", "ta", "对方")
"""代词式（中文）：代替称呼的代词。"""
ADDRESS_EN: tuple[str, ...] = (
    "tell", "reply to", "reply", "message", "email", "text", "notify", "inform", "write to",
    "say to", "ask",
)
"""英文式：后隔一个空格是称呼或代词的动词；另有 ``let … know``。"""
ADDRESS_EN_PRONOUNS: tuple[str, ...] = ("him", "her", "them")
"""英文式的代词。"""
SAY_GAP = 4
VERB_GAP = 2
PRONOUN_SPAN = 16
NEGATION_LOOKBACK = 6
LET_KNOW_WORDS = 4
"""``let <称呼> … know``：称呼之后几个词以内要有 ``know``。"""

REPLY_WORDS: Mapping[str, tuple[str, ...]] = {
    "accepted": ("没问题", "参加", "接受", "答应", "可以", "去", "行", "accept", "attend", "join",
                 "yes", "sure"),
    "declined": ("参加不了", "去不了", "来不了", "去不成", "不行", "推掉", "拒绝", "谢绝",
                 "decline", "can't make it", "no"),
    "tentative": ("说不准", "可能", "待定", "再看", "再说", "maybe", "tentative"),
}
"""回复邀请的说法（契约稿第 3.4 节第 3 条第 7 款）。"""
REPLY_IDIOMS: Mapping[str, ReplyClass | None] = {
    "no problem": None, "no worries": None, "not sure": "tentative",
}
"""比契约稿多认的习语：None 表示判不准（防「no」「sure」把它们翻成相反的类）。"""
REPLY_NEGATORS: tuple[str, ...] = (
    "不", "没", "别", "甭", "无法", "不能", "不想", "不会", "没法",
    "not", "can't", "cannot", "won't", "don't", "do not", "will not", "never",
)
"""否定前缀：紧挨时把 accepted、declined 翻成相反类，翻 tentative 算判不准。"""
REPLY_NEAR = 4
"""契约稿：不紧挨的否定前缀在命中词前 4 个字以内算判不准（本实现取整个分句，含这个窗口）。"""
REPLY_NEAR_WORDS = 3
"""同上，英文按 3 个词（本实现取整个分句，含这个窗口）。"""

_ADDRESS_CLAUSE_END = frozenset("。！？；;.!?")
"""交代说法的否定回看不跨过这些标点。"""
_REPLY_CLAUSE_END = frozenset("，。！？、；,.!?;")
"""回复说法的分句边界。"""
_XING_AFTER = frozenset("吧啊呀的")
"""「行吧」「行啊」……"""
_APOSTROPHES = str.maketrans({"’": "'", "‘": "'", "ʼ": "'", "＇": "'",
                              "`": "'"})
_T2S = str.maketrans(
    "別說講給對嚮訴轉會覆復問發帶話準許暫頭沒題參應來絕謝無認",
    "别说讲给对向诉转会复复问发带话准许暂头没题参应来绝谢无认",
)
"""词表里出现的繁体字 → 简体（只为认得出繁体写的否定、交代与回复）。"""
_ASCII_WORD = re.compile(r"[a-z0-9']+")
_A_NOT_A = re.compile(r"(\w)[不没]\1")


def _clusters(text: str) -> list[tuple[int, str]]:
    """按「基字 + 其后的组合附加符」切开，每段做 NFKC 与 casefold：交回（原文起点，归一后的串）。"""
    out: list[tuple[int, str]] = []
    start = 0
    for i in range(1, len(text) + 1):
        if i < len(text) and unicodedata.category(text[i]).startswith("M"):
            continue
        out.append((start, unicodedata.normalize("NFKC", text[start:i]).casefold()))
        start = i
    return out


def fold(text: str) -> tuple[str, tuple[int, ...]]:
    """归一成只剩字母与数字的小写串，并交回每个字在原文里的下标（与 ``said_in`` 同样的归一）。"""
    chars: list[str] = []
    positions: list[int] = []
    for start, piece in _clusters(text):
        for ch in piece:
            if unicodedata.category(ch)[0] in "LN":
                chars.append(ch)
                positions.append(start)
    return "".join(chars), tuple(positions)


def _plain(text: str) -> tuple[str, tuple[int, ...]]:
    """平文：NFKC、casefold、空白压成一个空格、去格式字符、弯引号归一、词表繁体归简；保留标点。"""
    chars: list[str] = []
    positions: list[int] = []
    for start, piece in _clusters(text):
        for ch in piece.translate(_APOSTROPHES).translate(_T2S):
            if ch.isspace():
                if chars and chars[-1] != " ":
                    chars.append(" ")
                    positions.append(start)
                continue
            if unicodedata.category(ch)[0] in "CM":
                continue
            chars.append(ch)
            positions.append(start)
    while chars and chars[-1] == " ":
        chars.pop()
        positions.pop()
    return "".join(chars), tuple(positions)


def _is_ascii_word(ch: str) -> bool:
    """英文词里的字（字母、数字）。"""
    return ch.isascii() and ch.isalnum()


def _at(plain: str, i: int, word: str) -> bool:
    """``word`` 是否出现在 ``plain`` 的 ``i`` 处；词的两头是英文字母时要求词边界。"""
    if i < 0 or not plain.startswith(word, i):
        return False
    if _is_ascii_word(word[0]) and i > 0 and _is_ascii_word(plain[i - 1]):
        return False
    end = i + len(word)
    return not (_is_ascii_word(word[-1]) and end < len(plain) and _is_ascii_word(plain[end]))


def _find(plain: str, word: str) -> list[tuple[int, int]]:
    """``word`` 在 ``plain`` 里的全部出现（可重叠，按词边界规则）。"""
    spans: list[tuple[int, int]] = []
    i = plain.find(word)
    while i >= 0:
        if _at(plain, i, word):
            spans.append((i, i + len(word)))
        i = plain.find(word, i + 1)
    return spans


def _negation_spans(plain: str) -> list[tuple[int, int]]:
    """平文里全部否定词的位置（契约稿的词表，加上更保守多认的英文否定）。"""
    spans = [span for word in (*NEGATIONS, *_EXTRA_NEGATIONS_EN) for span in _find(plain, word)]
    spans.extend(m.span() for m in _NT_WORD.finditer(plain))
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
    plain, positions = _plain(said)
    for start, end in _negation_spans(plain):
        for i in range(start, end):
            if unicodedata.category(plain[i])[0] in "LN" and positions[i] not in covered:
                return True
    return False


def _is_numeral(ch: str) -> bool:
    """数字：Unicode 数字类字符或中文数字。"""
    return unicodedata.category(ch)[0] == "N" or ch in _NUMERAL_CHARS


def _bad_seam(dropped: str, kept: str) -> bool:
    """一处接缝（丢掉的字紧挨着用到的字）是否可能改了意思。"""
    return (_is_numeral(dropped) or _is_numeral(kept) or dropped in _NEG_CHARS
            or dropped in _QUESTION_CHARS or (_is_ascii_word(dropped) and _is_ascii_word(kept)))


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
        if _bad_seam(dropped.translate(_T2S), kept):
            return True
    return False


# ---- 交代发送 ----


def _clause_start(plain: str, i: int) -> int:
    """``i`` 所在分句的开头（不跨过句末标点）。"""
    j = i
    while j > 0 and plain[j - 1] not in _ADDRESS_CLAUSE_END:
        j -= 1
    return j


def _clear(plain: str, negations: Sequence[tuple[int, int]], start: int,
           gaps: Sequence[tuple[int, int]]) -> bool:
    """说法开头前 6 个字（同一分句）与说法内部的空隙里都没有否定词。"""
    zones = [(max(_clause_start(plain, start), start - NEGATION_LOOKBACK), start), *gaps]
    return not any(ns < z_end and z_start < ne
                   for ns, ne in negations for z_start, z_end in zones if z_start < z_end)


class _Text:
    """一条原话的平文，与它上面的称呼、代词、否定位置（``addressed`` 用）。"""

    def __init__(self, said: str, name: str, others: Sequence[str]) -> None:
        """算一次平文与各处位置。"""
        self.plain = _plain(said)[0]
        self.name = _plain(name)[0].strip()
        self.mentions = _find(self.plain, self.name) if self.name else []
        other_names = {_plain(o)[0].strip() for o in others} - {"", self.name}
        self.other_mentions = [s for o in other_names for s in _find(self.plain, o)]
        self.negations = _negation_spans(self.plain)

    def pronoun_ok(self, at: int) -> bool:
        """``at`` 处的代词指得回称呼：在某次称呼末尾之后 16 个字以内，中间没有别的对方的称呼。"""
        return any(me <= at and at - me <= PRONOUN_SPAN
                   and not any(me <= os < at for os, _ in self.other_mentions)
                   for _, me in self.mentions)

    def target_at(self, at: int, pronouns: Sequence[str]) -> int | None:
        """``at`` 处是称呼（或指得回称呼的代词）就交回它的末尾。"""
        if self.name and _at(self.plain, at, self.name):
            return at + len(self.name)
        for word in pronouns:
            if _at(self.plain, at, word) and self.pronoun_ok(at):
                return at + len(word)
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
            if any(t.plain.startswith(w, k) for w in ADDRESS_SAY) \
                    and _clear(t.plain, t.negations, i, [(end, k + 1)]):
                return True
    return False


def _verb_form(t: _Text) -> bool:
    """动宾式：「告诉、通知、回……」之后 2 个字以内是称呼（或代词）。"""
    for verb in ADDRESS_VERBS:
        for vs, ve in _find(t.plain, verb):
            for k in range(ve, min(ve + VERB_GAP, len(t.plain)) + 1):
                if t.target_at(k, ADDRESS_PRONOUNS) is not None \
                        and _clear(t.plain, t.negations, vs, [(ve, k)]):
                    return True
    return False


def _english_form(t: _Text) -> bool:
    """英文式：``tell Bob``、``reply to him``……；``let Bob … know``。"""
    for verb in ADDRESS_EN:
        for vs, ve in _find(t.plain, verb):
            if t.plain[ve:ve + 1] == " " and t.target_at(ve + 1, ADDRESS_EN_PRONOUNS) is not None \
                    and _clear(t.plain, t.negations, vs, []):
                return True
    for ls, le in _find(t.plain, "let"):
        end = t.target_at(le + 1, ADDRESS_EN_PRONOUNS) if t.plain[le:le + 1] == " " else None
        if end is None:
            continue
        if "know" in _ASCII_WORD.findall(t.plain[end:])[:LET_KNOW_WORDS] \
                and _clear(t.plain, t.negations, ls, []):
            return True
    return False


def addressed(said: str, name: str, *, others: Sequence[str]) -> bool:
    """主人是否交代了发给 ``name``：四种说法之一成立，且说法前 6 个字（同一分句）没有否定。

    ``others`` 是这次动作别的对方的称呼：代词与它的称呼之间隔着它们就不算指回来。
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
_NEGATORS = tuple(sorted(REPLY_NEGATORS, key=len, reverse=True))


def _xing_ok(plain: str, i: int) -> bool:
    """「行」只在独立成句或句末才算：前面是句首、标点或空白，后面是句末、标点（可隔「吧啊呀的」）。"""
    if i > 0 and plain[i - 1] not in _REPLY_CLAUSE_END and plain[i - 1] != " ":
        return False
    j = i + 1
    if j < len(plain) and plain[j] in _XING_AFTER:
        j += 1
    return j == len(plain) or plain[j] in _REPLY_CLAUSE_END


_Hit = tuple[int, int, "ReplyClass | None"]
"""一个命中的回复说法：（起点，终点，类；None 是判不准）。"""


def _take(plain: str, taken: list[bool],
          table: Sequence[tuple[str, ReplyClass | None]]) -> list[_Hit]:
    """按表的顺序（长词在前）认出词，认过的字不再参与；交回（起点，终点，类）。"""
    hits: list[_Hit] = []
    for word, cls in table:
        for start, end in _find(plain, word):
            if any(taken[start:end]) or (word == "行" and not _xing_ok(plain, start)):
                continue
            taken[start:end] = [True] * (end - start)
            hits.append((start, end, cls))
    return hits


def _flip(cls: ReplyClass | None) -> ReplyClass | None:
    """紧挨的否定：接受 ↔ 谢绝；待定与判不准都是判不准。"""
    if cls == "accepted":
        return "declined"
    if cls == "declined":
        return "accepted"
    return None


def _judge(plain: str, hit: _Hit,
           negators: Sequence[tuple[int, int]]) -> ReplyClass | None:
    """一个命中词带上否定之后的类；判不准交回 None。"""
    start, end, cls = hit
    if end < len(plain) and plain[end] in "不没":
        return None
    before = [(ns, ne) for ns, ne in negators
              if ne <= start and not any(c in _REPLY_CLAUSE_END for c in plain[ne:start])]
    if not before:
        return cls
    adjacent = [n for n in before if plain[n[1]:start] in ("", " ")]
    if len(before) == 1 and adjacent:
        return _flip(cls)
    return None


def _is_question(plain: str) -> bool:
    """问句：带问号、「吗」，或「去不去」这种正反问。"""
    return "?" in plain or "吗" in plain or _A_NOT_A.search(plain) is not None


def reply_class(said: str) -> ReplyClass | None:
    """回复邀请的说法归哪一类；恰好一类且没有判不准才交回那一类，否则 None。"""
    plain, _ = _plain(said)
    if not plain or _is_question(plain):
        return None
    taken = [False] * len(plain)
    hits = _take(plain, taken, _REPLY_TABLE)
    negators = [(s, e) for s, e, _ in _take(plain, taken, [(n, None) for n in _NEGATORS])]
    classes: set[ReplyClass | None] = {_judge(plain, hit, negators) for hit in hits}
    if len(classes) != 1 or None in classes:
        return None
    return classes.pop()


def fresh(at: datetime, now: datetime) -> bool:
    """消息时间在 ``now`` 之前 24 小时以内（含边界），不在将来。"""
    return now - FRESH_FOR <= at <= now


def says(said: str, *, names: Sequence[str], content: Sequence[str],
         reply: ReplyClass | None) -> bool:
    """第 3 条第 4–7 款合起来：正文拼得出、没丢否定、没删字改意、交代了每个对方，答复对得上。

    ``content`` 为空时不查第 4–6 款（只回邀请）；``reply`` 为 None 时不查第 7 款。
    """
    for segment in content:
        used = compose(segment, said, extras=names)
        if used is None or dropped_negation(said, used) or dropped_meaning(said, used):
            return False
    if content and not all(addressed(said, name, others=[o for o in names if o != name])
                           for name in names):
        return False
    return reply is None or reply_class(said) == reply
