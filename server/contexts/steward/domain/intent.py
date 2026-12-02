"""领会：模型对主人一句话的结构化理解，按这份模式出参。"""

from __future__ import annotations

import unicodedata
from datetime import datetime  # noqa: TC003  pydantic 运行时需要
from typing import Literal

from pydantic import BaseModel, ConfigDict, Field, field_validator


class FactDraft(BaseModel):
    """主人说出的一条事实草稿。"""

    model_config = ConfigDict(extra="forbid")

    subject: str
    predicate: str
    value: str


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
    park: bool = False

    @classmethod
    def trivial(cls, literal: str) -> Intent:
        """领会不出时的占位：目的即字面，置信度 0，不开委托。"""
        return cls(literal=literal, goal=literal, confidence=0, is_commission=False)
