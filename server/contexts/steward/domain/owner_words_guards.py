"""「主人说的」的守卫：哪些说法一律判不准（安全评审后收紧，只收紧不放宽）。

契约稿第 3.4 节第 3 条写了「判不准一律不核」。规则层能拼出、能认出交代的话，仍可能不是主人此刻
要发的意思；下面这些一律当判不准（``owner_words.says`` 交回假，降级成管家拟的、主人一点就发）：

- ``message_unclear``（整条消息）：条件、假设、让步（「如果」「除非」「if」「unless」……）；问句
  （问号、「是不是」「该不该」「要不要」、正反问、「吗」、句末「呢」、「should I」……；
  「X问能不能……」
  是对方的问题，不算主人在问）；已做（「已经」、交代动词后紧跟「过」「了」、「already」「told」）；
  引号与转述（「」『』“”"、成对的单引号、「发来」「让我」「wrote」「said to」……）；玩笑
  （「开玩笑」「kidding」……）；自我更正（「不对」「我是说」「no wait」「actually」、
  单独成句的「不」「no」）；
- ``reply_unclear``（回复邀请的整条消息）：转折（「但是」「不过」「but」……）、
  反悔（「算了」「取消」……）、
  反讽（「as if」「yeah right」）、骂词（「个鬼」「个屁」「你的」）、感叹的「我去！」；
- ``lone_ok``：单字的「去」「行」「可以」要独立成分句（前面最多是「我」与紧挨的否定，再往前只能是
  「……会」「……邀请」这类说邀请的词），后面只跟语气词；
- ``pronoun_subject_dropped``：片段在原话里紧挨的前一个词是人称代词、而它被丢掉了
  （「跟老张说我被开除了」拼成「老张被开除了」）；代词本身是交代的对象（「你回他没问题」里的「他」）时不算。

全部在平文上做（``owner_words_text.plain``），不 import IO。
"""

from __future__ import annotations

import re
from bisect import bisect_left
from typing import TYPE_CHECKING

from server.contexts.steward.domain.owner_words_text import at, clauses, find, plain

if TYPE_CHECKING:
    from collections.abc import Sequence

CONDITIONS: tuple[str, ...] = (
    "如果", "要是", "假如", "假设", "万一", "除非", "否则", "的话", "倘若", "若是",
    "if", "unless", "in case", "suppose", "supposing", "assuming",
)
"""条件、假设、让步。"""
QUESTIONS: tuple[str, ...] = (
    "?", "是不是", "该不该", "要不要", "吗", "should i", "shall i", "do i", "should we", "shall we",
)
"""问句（另有正反问与句末「呢」）。"""
DONE_VERBS: tuple[str, ...] = (
    "说", "讲", "告诉", "回", "发", "通知", "提醒", "问", "答复", "回复", "转告", "知会",
)
"""交代动词：后面紧跟「过」「了」就是已经做过。"""
DONE: tuple[str, ...] = ("已经", "already", "did tell", "told")
"""已做。"""
RELAYS: tuple[str, ...] = (
    "发来", "转发", "转给我", "让我", "叫我", "要我", "wrote", "said to", "asked me to",
    "forwarded",
)
"""转述、转发、替别人传话。"""
QUOTE_CHARS = frozenset("「」『』“”\"")
"""引号。"""
JOKES: tuple[str, ...] = ("开玩笑", "说着玩", "逗你", "kidding", "joking", "jk")
"""玩笑。"""
CORRECTIONS: tuple[str, ...] = (
    "不对", "不是", "哦不", "错了", "我是说", "改成", "no wait", "i mean", "actually",
)
"""自我更正（另有单独成句的「不」「no」）。"""
TURNS: tuple[str, ...] = ("但是", "但", "可是", "不过", "却", "but", "however", "though", "yet")
"""转折。"""
REGRETS: tuple[str, ...] = ("算了", "取消", "不用了", "作罢", "never mind", "cancel")
"""反悔。"""
IRONY: tuple[str, ...] = ("as if", "yeah right")
"""反讽。"""
CURSES: tuple[str, ...] = ("个鬼", "个屁", "你的", "你个")
"""骂词（「去你的」「可以个鬼」）。"""
HEDGES: tuple[str, ...] = ("wish", "would", "i'd", "hope", "'d like")
"""愿望与客气话（「I wish I could attend」「I'd like to attend」）：回复判不准（复评 B）。"""
TRAILING_NEGATIONS: tuple[str, ...] = ("not", "no", "never", "不", "没")
"""句尾独立的否定（「sure, NOT」「maybe not」）：回复判不准（复评 D）。"""
LONE_WORDS = frozenset({"去", "行", "可以"})
"""要独立成分句才算数的单字回复。"""
INVITE_WORDS: tuple[str, ...] = ("会", "饭局", "邀请", "约", "活动")
"""说邀请的词：「老周那个会我去」「银行那个会可以」。"""
SUBJECTS: tuple[str, ...] = ("我们", "我也", "我就", "我")
"""单字回复前面可以有的主语。"""
PARTICLES = frozenset("了吧啊呀的哈啦嘛")
"""单字回复后面可以跟的语气词。"""
PRONOUNS: tuple[str, ...] = (
    "我们", "你们", "他们", "她们", "咱们", "我", "你", "他", "她", "咱",
    "i", "you", "he", "she", "we", "they",
)
"""人称代词（删主语改意用）。"""
ADDRESSEE_BEFORE: tuple[str, ...] = (
    "回复", "答复", "告诉", "通知", "转告", "提醒", "知会", "回给", "发给", "回", "问",
    "跟", "和", "给", "对", "同", "向",
    "tell", "ask", "reply to", "message", "email", "text", "notify", "inform", "write to",
    "say to", "let",
)
"""紧挨在代词前时，代词是交代的对象（「你回他」），不是被删的主语。"""

_SENTENCE_END = frozenset("，。！？、；,.!?;")
_A_NOT_A = re.compile(r"(\w)[不没]\1")
_PAIRED_SINGLE = re.compile(r"(?:^|[^a-z0-9])'[^']+'(?:[^a-z0-9]|$)")
_DONE_AFTER = re.compile("(?:" + "|".join(DONE_VERBS) + ")[过了]")
_WOW = re.compile(r"去[了啊呀]*!")


def has_any(text: str, words: Sequence[str]) -> bool:
    """平文里有没有其中任一个词（英文按词边界）。"""
    return any(find(text, word) for word in words)


def _a_not_a_question(text: str) -> bool:
    """正反问（「去不去」「能不能」）；紧跟在「问」后面的是对方的问题，不算。"""
    return any(m.start() == 0 or text[m.start() - 1] != "问" for m in _A_NOT_A.finditer(text))


def _question(text: str) -> bool:
    """问句。"""
    if has_any(text, QUESTIONS) or _a_not_a_question(text):
        return True
    return any(text[s:e].rstrip().endswith("呢") for s, e in clauses(text, _SENTENCE_END))


def _quoted(text: str) -> bool:
    """有引号（双引号、书名号式引号或成对的单引号）。"""
    return any(ch in QUOTE_CHARS for ch in text) or _PAIRED_SINGLE.search(text) is not None


def _corrected(text: str) -> bool:
    """自我更正。"""
    if has_any(text, CORRECTIONS):
        return True
    return any(text[s:e].strip() in ("不", "no") for s, e in clauses(text, _SENTENCE_END))


def message_unclear(said: str) -> bool:
    """整条消息有条件、问句、已做、引号转述、玩笑或自我更正：判不准。"""
    text = plain(said)[0]
    return (has_any(text, CONDITIONS) or _question(text) or has_any(text, DONE)
            or _DONE_AFTER.search(text) is not None or has_any(text, RELAYS) or _quoted(text)
            or has_any(text, JOKES) or _corrected(text))


def reply_unclear(text: str) -> bool:
    """回复邀请的整条消息（平文）有转折、反悔、反讽、骂词、条件、愿望或感叹的「我去！」：判不准。"""
    return (has_any(text, TURNS) or has_any(text, REGRETS) or has_any(text, IRONY)
            or has_any(text, CURSES) or has_any(text, CONDITIONS) or has_any(text, HEDGES)
            or _WOW.search(text) is not None)


def trailing_negation(text: str, taken: Sequence[bool]) -> bool:
    """句尾（去掉标点与空白）是一个没被回复词用掉的否定词（复评 D）。"""
    end = len(text)
    while end > 0 and not text[end - 1].isalnum():
        end -= 1
    for word in TRAILING_NEGATIONS:
        start = end - len(word)
        if start >= 0 and at(text, start, word) and text[start:end] == word \
                and not any(taken[start:end]) and start > 0:
            return True
    return False


def _strip_end(text: str, words: Sequence[str]) -> str:
    """去掉结尾的一个词（按给的顺序，先长后短）。"""
    for word in words:
        if text.endswith(word):
            return text[:-len(word)]
    return text


def lone_ok(text: str, start: int, end: int, negators: Sequence[str]) -> bool:
    """单字回复（「去」「行」「可以」）是否独立成分句；不是就判不准。"""
    cs = max((i + 1 for i in range(start) if text[i] in _SENTENCE_END), default=0)
    ce = next((i for i in range(end, len(text)) if text[i] in _SENTENCE_END), len(text))
    if any(ch not in PARTICLES for ch in text[end:ce].strip()):
        return False
    head = _strip_end(_strip_end(text[cs:start].rstrip(), negators), SUBJECTS).rstrip()
    return not head or head.endswith(INVITE_WORDS)


def _trailing_pronoun(head: str) -> str | None:
    """``head`` 结尾的人称代词（英文按词边界）。"""
    for word in PRONOUNS:
        if head.endswith(word) and at(head, len(head) - len(word), word):
            return word
    return None


def pronoun_subject_dropped(said: str, used: Sequence[tuple[int, int]]) -> bool:
    """某个片段在原话里紧挨的前一个词是人称代词，而这个代词被丢掉了（不是交代的对象）。"""
    covered = {i for a, b in used for i in range(a, b)}
    text, positions = plain(said)
    for a, _ in used:
        k = bisect_left(positions, a)
        while k > 0 and text[k - 1] == " ":
            k -= 1
        word = _trailing_pronoun(text[:k])
        if word is None:
            continue
        ps = k - len(word)
        if any(positions[i] in covered for i in range(ps, k)):
            continue
        before = text[:ps].rstrip()
        if not any(before.endswith(w) and at(before, len(before) - len(w), w)
                   for w in ADDRESSEE_BEFORE):
            return True
    return False
