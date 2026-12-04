"""「主人说的」核对用的文字基础：归一、平文、按词边界找词、称呼与代词的边界、称谓形状。

只做字符串处理，不 import IO。``owner_words.py`` 与 ``owner_words_guards.py`` 共用。

- ``fold``：与 ``domain/intent.py::said_in`` 同样的归一（NFKC、不分大小写、只留字母与数字），
  同时记下每个字在原文里的下标；
- ``plain``：「平文」，NFKC、不分大小写、空白压成一个空格、**不去标点**；另外去掉零宽等格式字符
  与组合附加符（「ńot」认作「not」），弯引号归成 ``'``，常见的西里尔、希腊同形字归成拉丁字母，
  词表里出现的繁体字归成简体。只用来认词（否定、交代、回复、守卫），不用于拼接；
- ``find``：按词边界找词（词的两头是英文字母时要求两边不是英文字母或数字）；
- ``name_spans``：称呼的出现，排除「老板娘」「Bob's」这类称呼后面接着别的人的写法；
- ``pronoun_spans``：代词的出现，排除「他们、其他、他人」；
- ``title_like``：一段字里有没有像称谓的东西（「老李」「小王」「李总」……）。
"""

from __future__ import annotations

import re
import unicodedata
from typing import TYPE_CHECKING, Literal

if TYPE_CHECKING:
    from collections.abc import Mapping

APOSTROPHES = str.maketrans({"’": "'", "‘": "'", "ʼ": "'", "＇": "'",
                             "`": "'"})
"""弯引号、全角撇号归成 ``'``。"""
T2S = str.maketrans(
    "別說講給對嚮訴轉會覆復問發帶話準許暫頭沒題參應來絕謝無認們過經這開讓該兩萬億嗎聲",
    "别说讲给对向诉转会复复问发带话准许暂头没题参应来绝谢无认们过经这开让该两万亿吗声",
)
"""词表里出现的繁体字 → 简体（只为认得出繁体写的否定、交代、回复与守卫词）。"""
HOMOGLYPHS = str.maketrans({
    "а": "a", "е": "e", "о": "o", "р": "p", "с": "c", "у": "y", "х": "x", "і": "i",
    "ј": "j", "ѕ": "s", "ԁ": "d", "ӏ": "l", "һ": "h", "ԛ": "q", "ԝ": "w", "к": "k",
    "α": "a", "ο": "o", "ι": "i", "κ": "k", "ν": "v", "ρ": "p", "τ": "t", "υ": "u",
    "χ": "x", "ε": "e",
})
"""常见的西里尔、希腊同形字 → 拉丁字母（casefold 之后的小写）。"""

_NAME_TAILS = ("那边的人", "太太", "夫人", "老婆", "老公", "儿子", "女儿", "娘", "家", "妈", "爸",
               "们", "的")
"""称呼后面紧跟这些就是在说别人（「老板娘」「老张家」「老张的老婆」），不算命中这个称呼。"""
_OWN_TAILS = ("的会", "的邀请", "的饭局", "的约", "的活动")
"""「老周的会」是在说这个人的邀请，仍算命中。"""
_PRONOUN_NOT = {"他": ("们", "人"), "她": ("们",)}
"""「他们」「他人」「她们」不是指一个人的代词。"""
_TITLE = re.compile(
    r"[老小阿][一-鿿]|[一-鿿](?:总|哥|姐|叔|姨|老师|经理|主任|先生|女士|小姐|师傅)")
"""像称谓的形状：「老李」「小王」「阿强」「李总」「王老师」……"""


def is_ascii_word(ch: str) -> bool:
    """英文词里的字（字母、数字）。"""
    return ch.isascii() and ch.isalnum()


def clusters(text: str) -> list[tuple[int, str]]:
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
    for start, piece in clusters(text):
        for ch in piece:
            if unicodedata.category(ch)[0] in "LN":
                chars.append(ch)
                positions.append(start)
    return "".join(chars), tuple(positions)


def _bare(piece: str) -> str:
    """去组合附加符（NFKD 去 Mn 再 NFC），再做撇号、同形字与繁简归一。"""
    decomposed = unicodedata.normalize("NFKD", piece)
    stripped = "".join(ch for ch in decomposed if not unicodedata.category(ch).startswith("M"))
    return unicodedata.normalize("NFC", stripped).translate(APOSTROPHES).translate(
        HOMOGLYPHS).translate(T2S)


def plain(text: str) -> tuple[str, tuple[int, ...]]:
    """平文与每个字在原文里的下标（见模块说明）。"""
    chars: list[str] = []
    positions: list[int] = []
    for start, piece in clusters(text):
        for ch in _bare(piece):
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


def at(text: str, i: int, word: str) -> bool:
    """``word`` 是否出现在 ``text`` 的 ``i`` 处；词的两头是英文字母时要求词边界。"""
    if i < 0 or not word or not text.startswith(word, i):
        return False
    if is_ascii_word(word[0]) and i > 0 and is_ascii_word(text[i - 1]):
        return False
    end = i + len(word)
    return not (is_ascii_word(word[-1]) and end < len(text) and is_ascii_word(text[end]))


def find(text: str, word: str) -> list[tuple[int, int]]:
    """``word`` 在 ``text`` 里的全部出现（可重叠，按词边界规则）。"""
    spans: list[tuple[int, int]] = []
    if not word:
        return spans
    i = text.find(word)
    while i >= 0:
        if at(text, i, word):
            spans.append((i, i + len(word)))
        i = text.find(word, i + 1)
    return spans


def name_at(text: str, i: int, name: str) -> bool:
    """``i`` 处是这个称呼本人：词边界之外，后面不接「娘、家、的……」或英文 ``'s``。"""
    if not at(text, i, name):
        return False
    rest = text[i + len(name):]
    if rest.startswith(_OWN_TAILS):
        return True
    if rest.startswith(_NAME_TAILS):
        return False
    return not (is_ascii_word(name[-1]) and rest.startswith("'s"))


def name_spans(text: str, name: str) -> list[tuple[int, int]]:
    """称呼本人在平文里的全部出现（``name`` 已是平文）。"""
    return [(s, e) for s, e in find(text, name) if name_at(text, s, name)]


def name_in(said: str, name: str) -> bool:
    """称呼本人是否出现在原话里（平文上按 ``name_at`` 的边界认）。"""
    wanted = plain(name)[0].strip()
    return bool(wanted) and bool(name_spans(plain(said)[0], wanted))


def pronoun_at(text: str, i: int, word: str) -> bool:
    """``i`` 处是指一个人的代词（「他们、其他、他人」不算）。"""
    if not at(text, i, word):
        return False
    if word in ("他", "她") and i > 0 and text[i - 1] == "其":
        return False
    return not text[i + len(word):].startswith(_PRONOUN_NOT.get(word, ()))


def title_like(segment: str) -> bool:
    """这段字里有没有像称谓的东西（平文）。"""
    return _TITLE.search(segment) is not None


def clauses(text: str, ends: frozenset[str]) -> list[tuple[int, int]]:
    """按 ``ends`` 里的标点切成分句：交回各分句的（起点，终点），不含标点。"""
    out: list[tuple[int, int]] = []
    start = 0
    for i, ch in enumerate(text):
        if ch in ends:
            out.append((start, i))
            start = i + 1
    out.append((start, len(text)))
    return out


# ---- 词表（契约稿第 3.4 节第 3 条的词表与本实现多认的；``owner_words`` 原样转出）----

ReplyClass = Literal["accepted", "declined", "tentative"]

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
EXTRA_NEGATIONS_EN: tuple[str, ...] = ("no", "cannot", "nor", "without")
"""比契约稿多认的英文否定（另有以 ``n't`` 结尾的词，见 ``NT_WORD``）。"""
NT_WORD = re.compile(r"(?<![a-z0-9])[a-z]+n't(?![a-z0-9])")
NEG_CHARS = frozenset("不没沒未非无無莫别別甭勿")
"""单字否定：拼接时紧挨着用到的字被丢掉就不核（``dropped_meaning``）。"""
QUESTION_CHARS = frozenset("吗嗎呢")
"""问句语气：同上。"""
NUMERAL_CHARS = frozenset("零〇一二三四五六七八九十百千万萬亿億两兩半廿卅")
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

ADDRESS_CLAUSE_END = frozenset("。！？；;.!?")
"""交代说法的否定回看不跨过这些标点。"""
REPLY_CLAUSE_END = frozenset("，。！？、；,.!?;")
"""回复说法的分句边界。"""
XING_AFTER = frozenset("吧啊呀的")
"""「行吧」「行啊」……"""
ASCII_WORD = re.compile(r"[a-z0-9']+")
A_NOT_A = re.compile(r"(\w)[不没]\1")
EXTRA_REPLY_NEGATORS: tuple[str, ...] = ("未", "无", "懒得", "非", "unable")
"""比契约稿多认的否定前缀（安全评审 2）。"""
