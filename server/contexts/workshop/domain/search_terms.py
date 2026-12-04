"""匠人搜索词：清洗与形状限制（纯领域）。

``scrub_query``、``ScrubPolicy``/``scrub`` 与 ``steward/domain/search_terms.py`` 里的同名者同一口径（后者是 N4 的
更严清洗：删联系方式、主人没提过的人名、主人自己的名字、私事词与记忆里的私事值，归一后再找）；工坊不能跨上下文
import 管家的领域层（理由同 ``domain/labels.py``），故另写一份，测试断言两份对同一组输入结果相同。匠人联网代理用
``scrub``。``query_problem`` 防匠人把数据夹带进查询：网址、裸域名、邮箱、连续 7 位以上数字（数字之间的空格、
连字符、点不算断开；四位年份不算）都不让发。拼音、繁体写的人名绕得过（已知限制，收方是固定的搜索服务）。
"""

from __future__ import annotations

import re
import unicodedata
from dataclasses import dataclass
from typing import TYPE_CHECKING, Literal

if TYPE_CHECKING:
    from collections.abc import Collection

MAX_QUERY_CHARS = 200
"""一次查询至多多少字。"""

_URL = re.compile(r"(?i)(?:[a-z][a-z0-9+.-]*://|www\.)")
_DOMAIN = re.compile(r"(?i)(?<![\w.-])[a-z0-9-]+(?:\.[a-z0-9-]+)*\.[a-z]{2,}(?:[/:?#]|(?![\w.-]))")
_EMAIL = re.compile(r"[^\s@]+@[^\s@]+\.[^\s@]+")
_YEAR = re.compile(r"(?<!\d)(?:19|20)\d\d(?!\d)")
_JOINER = re.compile(r"(?<=\d)[\s\-.]+(?=\d)")
_DIGITS = re.compile(r"\d{7,}")


def scrub_query(query: str, *, owner_text: str, known_people: Collection[str]) -> str:
    """删掉出现在查询里、却没出现在主人原话里的已知人名，压空白；删空返回空串。"""
    cleaned = query
    # 先删长名，避免短名是长名子串时留下残片
    for name in sorted(known_people, key=len, reverse=True):
        if name and name in cleaned and name not in owner_text:
            cleaned = cleaned.replace(name, " ")
    return " ".join(cleaned.split())


def query_problem(query: str) -> str | None:
    """查询的形状不合规就交回一句原因（给匠人看）；合规交回 ``None``。"""
    text = query.strip()
    if not text:
        return "搜索词是空的"
    if len(text) > MAX_QUERY_CHARS:
        return f"搜索词超过 {MAX_QUERY_CHARS} 字"
    if _URL.search(text) or _DOMAIN.search(text):
        return "搜索词里不能有网址或域名"
    if _EMAIL.search(text):
        return "搜索词里不能有邮箱"
    if _DIGITS.search(_JOINER.sub("", _YEAR.sub("年", text))):
        return "搜索词里不能有连续 7 位以上的数字"
    return None


# ---- 第二版：更严的清洗 ``scrub``（与 steward/domain/search_terms.py 的 N4 那份同口径另写一份） ----
#
# ``scrub_query`` 上面一字不改（第一版 ``turn_checks.web_search`` 在用）。``scrub`` 只会删得更多：
# 人名留不留照 ``scrub_query`` 的办法（原话里逐字出现才留），另外删联系方式、主人自己的名字、私事词与
# 记忆里的私事值。找要删的东西一律在归一串上找（NFKC、不分大小写、不计空白与标点：「陈 静」「陈·静」
# 「john smith」「Ｔｏｍ」都认得出），再按下标映射删掉原串里对应的那一段。删掉的词不记，只记原因。

PRIVATE_TOPICS: tuple[str, ...] = (
    "病", "手术", "住院", "怀孕", "离婚", "婚姻", "家人", "孩子", "住址", "电话", "工资", "收入",
    "存款", "负债", "体检", "癌", "抑郁", "出轨", "贷款", "欠债", "看病", "就医",
)
"""问的一面是这些时算私事（设计稿第 5.2 节 PRIVATE；「癌」之后是安全评审补的）。"""

PRIVATE_WORDS: tuple[str, ...] = (
    *PRIVATE_TOPICS, "太太", "妻子", "丈夫", "老公", "老婆", "儿子", "女儿", "父母", "住在",
)
"""搜索词里要删的私事词（第 5.5 节第 4 条；「住在」是第 5.5 节用例 7 要求的加词）。"""

ASK_CHA = ("帮我查", "查一下", "查查", "查下", "查一查", "去查")
"""算「主人要查」的说法：私事词跟在这些后面（同一分句、10 个字以内）才算主人就是要查这个。"""

ASK_WINDOW = 10
"""私事词出现在「查」的说法之后多少个字以内。"""

MAX_QUERY = 60
"""清洗后的搜索词至多几个字。"""

ScrubReason = Literal["person_not_said", "owner_name", "contact", "private_topic",
                      "private_value"]

_SEP = r"[\s\-]?"
_CONTACTS = (
    re.compile(r"(?<!\d)\d{17}[\dXx](?![\dXx])"),                        # 身份证号
    re.compile(r"(?<!\d)\d{4}(?:" + _SEP + r"\d{4}){3}\d{0,3}(?!\d)"),     # 卡号（可分组）
    re.compile(r"(?<!\d)(?:\+?86" + _SEP + r")?1[3-9]\d(?:" + _SEP + r"\d){8}(?!\d)"),  # 手机号
    re.compile(r"(?<!\d)0\d{2,3}" + _SEP + r"\d{7,8}(?!\d)"),             # 座机
    re.compile(r"[\w.+-]+@[\w-]+(?:\.[\w-]+)+"),                          # 邮箱
)
_CLAUSE = re.compile(r"[，。！？；、,.!?;\n]")


@dataclass(frozen=True)
class ScrubPolicy:
    """一次清洗的依据。

    Attributes:
        owner_text: 引出这次查证的主人原话（盯着的取开的那一句）。
        known_people: 记忆里的人名与别名、领会出的人名。
        owner_names: 主人自己的名字与别名。
        private_values: 记忆里私事断言的值（关系、生日、住址、电话、邮箱、健康……）。
    """

    owner_text: str
    known_people: Collection[str]
    owner_names: Collection[str] = ()
    private_values: Collection[str] = ()


@dataclass(frozen=True)
class ScrubResult:
    """清洗结果：删空为 ``""``；每删一处记一个原因，不记删掉的词。"""

    query: str
    removed: tuple[ScrubReason, ...]


def _folded_map(text: str) -> tuple[str, list[int]]:
    """归一串（NFKC、casefold、只留字母与数字）与它每个字在原串里的下标。"""
    out: list[str] = []
    where: list[int] = []
    for i, ch in enumerate(text):
        for c in unicodedata.normalize("NFKC", ch).casefold():
            if unicodedata.category(c)[0] in "LN":
                out.append(c)
                where.append(i)
    return "".join(out), where


def fold(text: str) -> str:
    """归一成只剩字母与数字的小写串（同 ``said_in``：NFKC、去空白标点与符号）。"""
    return _folded_map(text)[0]


def _said(value: str, owner_text: str) -> bool:
    """``value`` 是否出现在原话里（归一后比较）。"""
    wanted = fold(value)
    return bool(wanted) and wanted in fold(owner_text)


def asked_for(word: str, owner_text: str) -> bool:
    """私事词是否紧跟在原话里「查」的说法之后（同一分句、``ASK_WINDOW`` 个字以内）。"""
    wanted = fold(word)
    asks = [fold(a) for a in ASK_CHA]
    for clause in _CLAUSE.split(owner_text):
        text = fold(clause)
        for ask in asks:
            at = text.find(ask)
            while at >= 0:
                tail = text[at + len(ask):at + len(ask) + ASK_WINDOW + len(wanted)]
                if wanted and wanted in tail:
                    return True
                at = text.find(ask, at + 1)
    return False


def _drop(text: str, needle: str, reason: ScrubReason,
          removed: list[ScrubReason]) -> str:
    """在归一串上找 ``needle`` 的每一处，删掉原串里对应的那一段，每处记一个原因。"""
    wanted = fold(needle)
    if not wanted:
        return text
    while True:
        folded, where = _folded_map(text)
        at = folded.find(wanted)
        if at < 0:
            return text
        start, end = where[at], where[at + len(wanted) - 1] + 1
        text = f"{text[:start]} {text[end:]}"
        removed.append(reason)


def _drop_contacts(text: str, owner_text: str, removed: list[ScrubReason]) -> str:
    """联系方式一律删（全角、分组写法、带 +86 的都认），除非这一串归一后在原话里。"""
    plain = unicodedata.normalize("NFKC", text)
    for pattern in _CONTACTS:
        for hit in pattern.findall(plain):
            if not _said(hit, owner_text):
                text = _drop(text, hit, "contact", removed)
    return text


def _finish(text: str, max_len: int) -> str:
    """压空白、丢掉只剩标点的碎片、截到 ``max_len`` 字；去掉标点后不足 2 个字交回空串。"""
    joined = " ".join(t for t in text.split() if fold(t))[:max_len].strip()
    return joined if len(fold(joined)) >= 2 else ""


def scrub(query: str, policy: ScrubPolicy, *, max_len: int = MAX_QUERY) -> ScrubResult:
    """按设计稿第 5.5 节六条规则清洗一条搜索词（``max_len`` 给派工交代这类长文字用）。"""
    removed: list[ScrubReason] = []
    owner = policy.owner_text
    text = _drop_contacts(query, owner, removed)
    # 人名留不留同 scrub_query（原话里逐字出现才留），删的时候按归一串找，先删长的
    for name in sorted({n for n in policy.known_people if n}, key=len, reverse=True):
        if name not in owner:
            text = _drop(text, name, "person_not_said", removed)
    for name in sorted({n for n in policy.owner_names if n}, key=len, reverse=True):
        if not _said(name, owner):
            text = _drop(text, name, "owner_name", removed)
    for word in sorted(PRIVATE_WORDS, key=len, reverse=True):
        if not asked_for(word, owner):
            text = _drop(text, word, "private_topic", removed)
    for value in sorted({v.strip() for v in policy.private_values if v.strip()}, key=len,
                        reverse=True):
        if not _said(value, owner):
            text = _drop(text, value, "private_value", removed)
    return ScrubResult(_finish(text, max_len), tuple(removed))
