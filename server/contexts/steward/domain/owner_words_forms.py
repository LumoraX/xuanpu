"""「主人说的」的白名单句形（安全复评后协调者裁定 A–C）：只认这几种说法，其余一律判不准。

黑名单守卫（``owner_words_guards``）补不完，所以交代发送与只带答复改成「白名单句形」：
证据消息里要有一个分句（以 ``。！；!;`` 与换行为界，逗号不切）**恰好**是下面某一种，交回的是
核对用的「键」（``key``：平文再 ``fold``），由 ``owner_words.says`` 与正文、答复比对。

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
- 交代句（或答复句）之外的分句里有否定、条件、反悔、更正、问句、转述、转折的，判不准；同一条消息里
  有两句都合句形的，也判不准。

全部是字符串处理，不 import IO。
"""

from __future__ import annotations

import re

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
    fold,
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


def key(text: str) -> str:
    """比对用的键：平文（繁简、同形字、组合附加符归一）再只留字母与数字。"""
    return fold(plain(text)[0])[0]


def _clauses(said: str) -> list[str]:
    """按 ``。！；!;`` 与换行切分句，去掉空的。"""
    return [c for c in CLAUSE_SPLIT.split(said) if c.strip()]


def _trimmed(clause: str) -> str:
    """分句的平文，去掉首尾空白与末尾句号。"""
    text = plain(clause)[0].strip()
    while text and text[-1] in TRAILING:
        text = text[:-1]
    return text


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
    """A1：这个分句恰好是交代句就交回正文（平文）。"""
    text = _trimmed(clause)
    i = PREFIX.match(text)
    j = _head(text, i.end() if i else 0, name)
    if j is None:
        return None
    body = text[j:]
    for suffix in SUFFIXES:
        if body.endswith(suffix):
            body = body[:-len(suffix)]
            break
    body = body.strip(" ，,：:")
    return body or None


def _clean_ask(s: str, name: str) -> bool:
    """A2 的陈述 S：没有否定、条件、问句、转述、人称代词、别的称谓。"""
    return bool(s) and not (dirty(s) or any(ch in PRONOUN_CHARS for ch in s) or title_like(s)
                            or name in s)


def _a2_key(said: str, name: str) -> str | None:
    """A2：整条消息恰好是「称呼问能不能 S，你回他 答语」就交回 S + 答语 的键。"""
    text = _trimmed(said)
    parts = re.split(r"[，,。.]", text)
    if len(parts) != 2:
        return None
    ask = re.fullmatch(re.escape(name) + f"问(?:{_alt(ASK_MARKERS)})(.+)", parts[0])
    answer = re.fullmatch(
        f"你?(?:回|答复)(他|她|{re.escape(name)})说?({_alt(SHORT_ANSWERS)})(?:{_alt(PARTICLES)})?",
        parts[1])
    if ask is None or answer is None or not name_at(parts[0], 0, name):
        return None
    mentions = len(name_spans(text, name))
    if mentions != 1 + (answer.group(1) == name) or not _clean_ask(ask.group(1), name):
        return None
    return key(ask.group(1) + answer.group(2))


def content_key(said: str, name: str) -> str | None:
    """交代发送：白名单句形里的正文键；不合句形、合了两句、别的分句不干净都交回 None。"""
    wanted = plain(name)[0].strip()
    if not wanted:
        return None
    clauses = _clauses(said)
    hits = [(n, body) for n, c in enumerate(clauses) if (body := _a1_body(c, wanted))]
    if len(hits) == 1:
        n, body = hits[0]
        if any(dirty(c) for m, c in enumerate(clauses) if m != n):
            return None
        return key(body)
    if not hits:
        return _a2_key(said, wanted)
    return None


def _b_reply(clause: str, name: str) -> str | None:
    """B：这个分句恰好是答复句就交回要判的那段。"""
    text = _trimmed(clause)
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
    """只带答复：白名单句形里要判的那段；不合句形、合了两句、别的分句不干净都交回 None。"""
    wanted = plain(name)[0].strip()
    if not wanted:
        return None
    clauses = _clauses(said)
    hits = [(n, r) for n, c in enumerate(clauses) if (r := _b_reply(c, wanted))]
    if len(hits) != 1:
        return None
    n, reply = hits[0]
    if any(dirty(c) for m, c in enumerate(clauses) if m != n):
        return None
    return reply
