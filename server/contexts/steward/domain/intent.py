"""领会：模型对主人一句话的结构化理解，按这份模式出参。"""

from __future__ import annotations

import re
import unicodedata
from collections.abc import Mapping
from datetime import datetime
from typing import Any, Literal

from pydantic import BaseModel, ConfigDict, Field, field_validator

EntityKindArg = Literal["self", "person", "organization", "matter", "document"]
"""事实主语的严格种类：自己、人、组织/公司、项目/事项、文档/交付物（禁止以 person 兜底）。"""


class FactDraft(BaseModel):
    """主人说出的一条事实草稿；必须明确主语种类，文档类可附所属项目与属性。"""

    model_config = ConfigDict(extra="forbid")

    subject: str
    subject_kind: EntityKindArg
    predicate: str
    value: str
    matter_name: str | None = None
    folder: str = ""
    attributes: dict[str, str] = Field(default_factory=dict)


def _letters(text: str) -> str:
    """归一成只剩字母与数字的小写串：先 NFKC（全角换半角），再去掉空白、标点与符号。"""
    folded = unicodedata.normalize("NFKC", text).casefold()
    return "".join(ch for ch in folded if unicodedata.category(ch)[0] in "LN")


def said_in(value: str, text: str) -> bool:
    """``value`` 是否出现在主人的原话 ``text`` 里（不计空白、标点、大小写与全半角）。

    模型领会出的事实只有值真在原话里，才算「主人亲口说的」（``owner_said``）。
    """
    wanted = _letters(value)
    return bool(wanted) and wanted in _letters(text)


_ID_KEYS = ("id",)
"""键名是 ``id`` 或以 ``_id`` 结尾的是引用，不是给人看的字。"""
_ENUM_TOKEN = re.compile(r"^[a-z][a-z0-9_]*$")
"""``owner_promised`` 这类枚举记号：模式里的固定值，不是给人看的字。"""
SELF_SUBJECTS = frozenset({"self", "owner", "我", "主人"})
"""指主人自己的主语写法。"""
_OWNER_SPEAKS = ("我跟你说", "我和你说", "我告诉你", "跟你说", "和你说", "告诉你", "我说")
"""主人自己在说的说法；去掉之后再找转述的痕迹。"""
_HEARSAY = ("说", "告诉", "讲", "提到", "提过", "据", "听说", "表示", "称")
"""转述别人的话的痕迹：出现了就不算主人亲口说自己的事。"""
_NON_HEARSAY_WORDS = (
    "说明书", "说明", "解说", "小说", "学说", "传说",
    "名称", "职称", "简称", "全称", "昵称", "称呼", "对称", "统称",
    "数据", "依据", "根据", "单据", "凭据", "票据", "证据", "收据",
)
"""含「说/称/据」但并非转述动词的常见名词。"""
_CLAUSE_SPLIT = re.compile(r"[，。！？；,;!?\n]+")
_SELF_RECALL = re.compile(r"(?:说过了|说过|讲过了|讲过|提过了|提过)")
_SELF_RECALL_PREFIX = re.compile(
    r"^(?:我|主人|之前|以前|上次|昨天|前天|上周|上个月|刚才|刚刚|早就|已经|早已|当时|那时|那时候|"
    r"今天|今早|昨晚|[0-9一二三四五六七八九十两]+[号日天月周点时分]?的?(?:时候|早上|上午|中午|下午|晚上)?|"
    r"的|都|也|就|跟?你|和?你|对?你|在|这儿|这里|\s)*$"
)
"""只允许明确的时间/自称/副词作回顾式自述前导；带任何第三方称呼或代词一律仍判转述。"""


def _is_time(value: str) -> bool:
    """ISO 时间或日期（结构化的值，不是主人的措辞）。"""
    try:
        datetime.fromisoformat(value)
    except ValueError:
        return False
    return True


def _visible(payload: Any, key: str = "") -> list[str]:
    """命令入参里给人看的字串：跳过引用 id、ISO 时间、枚举记号与空串。"""
    if isinstance(payload, Mapping):
        return [s for k, v in payload.items() for s in _visible(v, str(k))]
    if isinstance(payload, list | tuple):
        return [s for item in payload for s in _visible(item, key)]
    if not isinstance(payload, str) or not payload.strip():
        return []
    if key in _ID_KEYS or key.endswith("_id") or _is_time(payload) \
            or _ENUM_TOKEN.match(payload):
        return []
    return [payload]


def verbatim_in(payload: Any, text: str) -> bool:
    """命令入参是否逐字出自主人原话：至少有一个给人看的字串，且每个都在原话里（``said_in``）。

    只有这样才能把来源记成 ``owner_said``；否则是管家拟的（I1）。
    """
    visible = _visible(payload)
    return bool(visible) and all(said_in(v, text) for v in visible)


def _strip_self_recall(clause: str) -> str:
    """分句里不含第三方主语的回顾式自述（如「4号的时候说过了」）剥掉自述动词，其余原样保留。"""
    match = _SELF_RECALL.search(clause)
    if match is None:
        return clause
    if _SELF_RECALL_PREFIX.match(clause[:match.start()]):
        return clause[:match.start()] + clause[match.end():]
    return clause


def _hearsay(text: str) -> bool:
    """原话里有没有转述别人的痕迹（先去掉主人自己「跟你说」、非转述复合词与回顾式自述）。"""
    rest = text
    for phrase in _OWNER_SPEAKS:
        rest = rest.replace(phrase, "")
    for word in _NON_HEARSAY_WORDS:
        rest = rest.replace(word, "")
    cleaned = "".join(_strip_self_recall(clause) for clause in _CLAUSE_SPLIT.split(rest))
    return any(mark in cleaned for mark in _HEARSAY)


def fact_anchored(fact: FactDraft, text: str) -> bool:
    """一条事实是否整条锚在主人原话里（I4）：值逐字在，主语也站得住，且不是转述。

    主语是主人自己时，原话要有「我」；具名主语要逐字出现。拿不准一律交回 False（记 inferred）。
    谓词是模型归一的键，不要求逐字。
    """
    if not said_in(fact.value, text) or _hearsay(text):
        return False
    if fact.subject_kind == "self" or fact.subject.strip().casefold() in SELF_SUBJECTS:
        return "我" in text
    return said_in(fact.subject, text)


class CommitmentDraft(BaseModel):
    """主人提到的一条承诺草稿，期限必须带时区。"""

    model_config = ConfigDict(extra="forbid")

    title: str
    due_at: datetime
    counterparty: str | None = None
    direction: Literal["owner_promised", "promised_to_owner"] = "owner_promised"

    @field_validator("due_at")
    @classmethod
    def _aware(cls, value: datetime) -> datetime:
        """拒绝无时区时间，避免按错时区解释期限。"""
        if value.tzinfo is None or value.utcoffset() is None:
            raise ValueError("due_at 必须带时区")
        return value


class Intent(BaseModel):
    """对一句话的领会：字面、真正的目的、前提、置信度与要归档的东西。"""

    model_config = ConfigDict(extra="forbid")

    literal: str
    goal: str
    premises: list[str] = Field(default_factory=list)
    confidence: float = Field(ge=0, le=1)
    is_commission: bool
    needs_outside: Literal["none", "owner_asked", "obviously_needed"] = "none"
    matter_hint: str | None = None
    facts: list[FactDraft] = Field(default_factory=list)
    commitments: list[CommitmentDraft] = Field(default_factory=list)
    people: list[str] = Field(default_factory=list)
    organizations: list[str] = Field(default_factory=list)
    park: bool = False

    @classmethod
    def trivial(cls, literal: str) -> Intent:
        """领会不出时的占位：目的即字面，置信度 0，不开委托。"""
        return cls(literal=literal, goal=literal, confidence=0, is_commission=False)
