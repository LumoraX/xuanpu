"""「主人说的」的白名单句形（安全复评后协调者裁定 A–C）：只认这几种说法，其余一律判不准。

黑名单守卫（``owner_words_guards``）补不完，所以交代发送与只带答复改成「白名单句形」：
整条证据消息（以 ``。！；!;`` 与换行分句，逗号不切）**恰好**是下面某一种；交回原文里正文的逐字形
（``exact``）或要判的答复，由 ``owner_words.says`` 与正文、答复比对。

- **A1 交代句**：``[前缀] (交代动词 称呼 | 跟/和/给/对/同/向 称呼 说/讲) [一声/一下] [：/,]``
  ``正文 [后缀]``。
  前缀只许「帮我、麻烦（你）、请（你）、你、please、pls」；中文称呼后面紧跟的必须是「说、讲、：、，」
  或空白（「老张头」「张总监」「老张三」都不认）；后缀只许「一声、一下、哈、啊、呀」。正文是称呼之后到
  后缀之前的**连续一段**，正文去掉称呼后要与它逐字相等（不再拼片段）。
- **A2 回应问题式**（为契约 q5「李总问能不能月底前交付，你回他没问题」保留的**唯一**拼接）：整条消息
  恰好两段（一个逗号或句号分开）：``称呼 问 <能不能|可不可以|能否|是否|可否> S`` 与
  ``[你] (回|答复) (他|她|称呼) [说] <答语> [啊/哈/呀]``。S 里不得有否定、条件、问句、转述、
  人称代词、别的称谓；答语只许「没问题、可以、行、不行、不可以」；称呼只出现在这两处；正文去掉称呼后要逐字等于
  S + 答语。范围就这么窄：多一段、多一个词、换一种问法都不认。
- **B 只带答复**：一个分句恰好是
  ``称呼 (的会|那个会|的邀请|的饭局|的约|的活动…) [我|我们] [否定] 回复词 [啊/哈/呀]``，
  或 ``(回|答复) 称呼 [说] [，] [否定] 回复词``，
  或 ``(tell|reply to|reply) <称呼>[,] <短答>``
  （短答见 ``EN_REPLIES``）。答复只在这个分句（第二、三种只在回复词那一段）上按契约规则判。
- **整条消息恰为一句**（第三轮复评 2）：A1 与 B 要求整条消息按 ``。！；!;`` 与换行切开后只有这一句
  （开头的客气话前缀、末尾的句末标点与语气词不算另一句）；A2 仍是恰好两段。多出任何一句（「草稿！」
  「等我开完会」换行）都判不准。
- **正文逐字比对**（第三轮复评 1）：正文与句形里的正文只做 NFKC、不分大小写、空白压成一个空格（有无
  空白要一致）、去掉开头称呼与紧随的「，,：:」、末尾的「。.!！」之后逐字相等（``exact``、``body_of``）；
  标点、符号、数字都算字（「3.5万」不等于「35万」，``bob@x.com`` 不等于 ``bobx.com``）。
  同形字、繁简、去附加符只用来认词（否定、称呼、动词），不用来判相等。A2 的「S + 答语」也这样比。

全部是字符串处理，不 import IO。
"""

from __future__ import annotations

import re
import unicodedata

from server.contexts.steward.domain.owner_words_guards import (
    CONDITIONS,
    CORRECTIONS,
    QUESTIONS,
    REGRETS,
    RELAYS,
    TURNS,
    has_any,
)
from server.contexts.steward.domain.owner_words_text import (
    ADDRESS_BEFORE,
    ADDRESS_EN,
    ADDRESS_VERBS,
    EXTRA_NEGATIONS_EN,
    EXTRA_REPLY_NEGATORS,
    NEG_CHARS,
    NEGATIONS,
    REPLY_NEGATORS,
    REPLY_WORDS,
    at,
    is_ascii_word,
    name_at,
    name_spans,
    plain,
    title_like,
)

CLAUSE_SPLIT = re.compile(r"[。！；!;\n\r]+")
"""分句的界（逗号不切）；在原文上切，换行还在。"""
PREFIX = re.compile(r"(?:(?:帮我|麻烦你|麻烦|请你|请|你|please|pls)[ ,，]*)*")
"""交代句开头可以有的客气话。"""
SAY_AFTER = ("说", "讲")
"""前置式里称呼后面的「说」；动宾式里也可以有。"""
SOFTENERS = ("一声", "一下")
"""「跟老张说一声」「告诉老张一下」。"""
SUFFIXES = ("一声", "一下", "哈", "啊", "呀")
"""交代句末尾可以有的语气。"""
TRAILING = frozenset("。.!！ ")
"""分句末尾去掉的标点与空白。"""
ASK_MARKERS = ("能不能", "可不可以", "能否", "是否", "可否")
"""A2 只认的正反问。"""
SHORT_ANSWERS = ("没问题", "不可以", "可以", "不行", "行")
"""A2 只认的答语。"""
INVITE_NOUNS = ("那个会", "那场会", "这个会", "的会", "那个邀请", "的邀请", "那个饭局", "的饭局",
                "那个约", "的约", "那个活动", "的活动")
"""B 第一种：称呼后紧跟的邀请。"""
EN_REPLIES = ("yes", "no", "sure", "maybe", "i accept", "i decline", "i'll attend", "i will attend",
              "i'll join", "i will join", "i can't make it", "i can't attend", "i cannot attend")
"""B 第三种：英文的短答。"""
PARTICLES = ("啊", "哈", "呀")
"""答复末尾可以有的语气。"""
OTHER_DIRTY = ("说", "讲", "告诉", "said", "says", "told")
"""交代句之外的分句里出现就当转述。"""
PRONOUN_CHARS = frozenset("我你他她咱")


def _alt(words: tuple[str, ...] | list[str]) -> str:
    """词表 → 正则的或（长的在前）。"""
    return "|".join(re.escape(w) for w in sorted(words, key=len, reverse=True))


_ZH_REPLY_WORDS = [w for ws in REPLY_WORDS.values() for w in ws if not is_ascii_word(w[0])]
_ZH_NEGATORS = [n for n in (*REPLY_NEGATORS, *EXTRA_REPLY_NEGATORS) if not is_ascii_word(n[0])]
_REPLY_TAIL = f"(?:{_alt(_ZH_NEGATORS)})?(?:{_alt(_ZH_REPLY_WORDS)})(?:{_alt(PARTICLES)})?"


def exact(text: str) -> str:
    """逐字比对用的形：只做 NFKC、不分大小写、空白压成一个空格并去掉首尾空白（复评 1）。

    标点、符号、数字、空格边界都保留；同形字、繁简、组合附加符**不**归一（那些只用来认词）。
    """
    return re.sub(r"\s+", " ", unicodedata.normalize("NFKC", text).casefold()).strip()


def _edges(text: str) -> str:
    """去掉开头的分隔标点与末尾的句末标点（逐字比对前，两边一样处理）。"""
    return text.lstrip(" ,:：，").rstrip(" 。.!！")


def body_of(segment: str, name: str) -> str:
    """正文的一段去掉开头的称呼与紧随的分隔标点、末尾的句末标点后的逐字形。"""
    text = exact(segment)
    head = exact(name)
    if head and text.startswith(head):
        text = text[len(head):]
    return _edges(text)


def _clauses(said: str) -> list[str]:
    """按 ``。！；!;`` 与换行切分句，去掉空的。"""
    return [c for c in CLAUSE_SPLIT.split(said) if c.strip()]


class _Clause:
    """一个分句的平文（去首尾空白与末尾句号），能把平文上的区间换回原文的逐字形。"""

    def __init__(self, raw: str) -> None:
        """算平文与下标。"""
        full, self._pos = plain(raw)
        self._raw = raw
        self._offset = len(full) - len(full.lstrip())
        text = full[self._offset:]
        while text and text[-1] in TRAILING:
            text = text[:-1]
        self.text = text
        self._full_len = len(full)

    def raw(self, start: int, end: int) -> str:
        """平文 ``[start, end)`` 在原文里的那段，做 ``exact``。"""
        a, b = start + self._offset, end + self._offset
        raw_end = self._pos[b] if b < self._full_len else len(self._raw)
        return exact(self._raw[self._pos[a]:raw_end])


def dirty(clause: str) -> bool:
    """交代句之外的分句有否定、条件、反悔、更正、问句、转述、转折。"""
    text = plain(clause)[0]
    return (any(ch in NEG_CHARS for ch in text)
            or has_any(text, (*NEGATIONS, *EXTRA_NEGATIONS_EN, *CONDITIONS, *REGRETS,
                              *CORRECTIONS, *QUESTIONS, *RELAYS, *TURNS, *OTHER_DIRTY)))


def _after_name(text: str, k: int, name: str, *, said_done: bool) -> int | None:
    """称呼末尾 ``k`` 之后的「说、一声、：」与空白；中文称呼后面紧跟别的字就不认。"""
    nxt = text[k:k + 1]
    if not said_done and not is_ascii_word(name[-1]) and nxt not in (*SAY_AFTER, "：", ":", "，",
                                                                   ",", " "):
        return None
    if is_ascii_word(name[-1]) and nxt not in (" ", ",", ":"):
        return None
    if not said_done and text.startswith(SAY_AFTER, k):
        k += 1
    for soft in SOFTENERS:
        if text.startswith(soft, k):
            k += len(soft)
            break
    while k < len(text) and text[k] in "：:，, ":
        k += 1
    return k


def _head(text: str, i: int, name: str) -> int | None:
    """``i`` 处起的交代头（动词 + 称呼，或 跟 + 称呼 + 说）；交回正文开头。"""
    for verb in sorted((*ADDRESS_VERBS, *ADDRESS_EN), key=len, reverse=True):
        start = i + len(verb) + (1 if is_ascii_word(verb[0]) else 0)
        if not at(text, i, verb) or (is_ascii_word(verb[0]) and text[start - 1:start] != " "):
            continue
        if name_at(text, start, name):
            return _after_name(text, start + len(name), name, said_done=False)
    if text[i:i + 1] in ADDRESS_BEFORE and name_at(text, i + 1, name):
        k = i + 1 + len(name)
        if text.startswith(SAY_AFTER, k):
            return _after_name(text, k + 1, name, said_done=True)
    return None


def _a1_body(clause: str, name: str) -> str | None:
    """A1：这个分句恰好是交代句就交回正文（原文的逐字形）。"""
    c = _Clause(clause)
    text = c.text
    i = PREFIX.match(text)
    j = _head(text, i.end() if i else 0, name)
    if j is None:
        return None
    end = len(text)
    for suffix in SUFFIXES:
        if text.endswith(suffix, j):
            end -= len(suffix)
            break
    if end <= j:
        return None
    return _edges(c.raw(j, end)) or None


def _clean_ask(s: str, name: str) -> bool:
    """A2 的陈述 S：没有否定、条件、问句、转述、人称代词、别的称谓。"""
    return bool(s) and not (dirty(s) or any(ch in PRONOUN_CHARS for ch in s) or title_like(s)
                            or name in s)


def _a2_body(said: str, name: str) -> str | None:
    """A2：整条消息恰好是「称呼问能不能 S，你回他 答语」就交回 S + 答语（原文的逐字形）。"""
    c = _Clause(said)
    nm = re.escape(name)
    m = re.fullmatch(
        f"{nm}问(?:{_alt(ASK_MARKERS)})([^，,。.]+)[，,。.]你?(?:回|答复)(他|她|{nm})说?"
        f"({_alt(SHORT_ANSWERS)})(?:{_alt(PARTICLES)})?", c.text)
    if m is None or not name_at(c.text, 0, name):
        return None
    mentions = len(name_spans(c.text, name))
    if mentions != 1 + (m.group(2) == name) or not _clean_ask(m.group(1), name):
        return None
    return c.raw(*m.span(1)) + c.raw(*m.span(3))


def content_body(said: str, name: str) -> str | None:
    """交代发送：整条消息恰好是一句白名单交代句（A1）或 A2，交回逐字形的正文；否则 None。"""
    wanted = plain(name)[0].strip()
    if not wanted:
        return None
    clauses = _clauses(said)
    if len(clauses) == 1:
        body = _a1_body(clauses[0], wanted)
        if body is not None:
            return body
    return _a2_body(said, wanted)


def _b_reply(clause: str, name: str) -> str | None:
    """B：这个分句恰好是答复句就交回要判的那段。"""
    text = _Clause(clause).text
    nm = re.escape(name)
    if name_at(text, 0, name) and re.fullmatch(
            f"{nm}(?:{_alt(INVITE_NOUNS)})(?:我们|我)?{_REPLY_TAIL}", text):
        return text
    zh = re.fullmatch(f"(?:回|答复){nm}说?[，,:：]?({_REPLY_TAIL})", text)
    if zh is not None and name_at(text, text.index(name), name):
        return zh.group(1)
    en = re.fullmatch(f"(?:tell|reply to|reply) {nm},? ({_alt(EN_REPLIES)})", text)
    if en is not None and name_at(text, text.index(name), name):
        return en.group(1)
    return None


def reply_text(said: str, name: str) -> str | None:
    """只带答复：整条消息恰好是一句白名单答复句，交回要判的那段；否则 None。"""
    wanted = plain(name)[0].strip()
    clauses = _clauses(said)
    if not wanted or len(clauses) != 1:
        return None
    return _b_reply(clauses[0], wanted)
