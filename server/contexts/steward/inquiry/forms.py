"""查证的命令与查询：入参模型、「更多」``matters`` 一栏的表单（契约稿第 13.2 节）。

- ``inquiry.open``：``owner_domain`` / ``create``，主人、管家可调，不可撤回（取消用 ``inquiry.cancel``）；
- ``inquiry.cancel``：``owner_domain`` / ``modify``，只许主人（拒绝清单里已有，处理函数再自查一次）；
- 查询 ``inquiry.list``。

``inquiry.open`` 在契约的入参后面加了两个可选字段（开工后的加法，设计稿第 8 节末尾）：``trigger``（管家
开的是主人要查还是明摆着要查；主人在「更多」里开的一律记 ``owner_form``）与 ``inline``（本轮出网许可里的
令牌：管家的 ``inquiry_check`` 在本轮里马上跑，处理函数只登记；模型经命令目录拿不到它）。``until`` 必须带
时区。入参模型都 ``extra="forbid"``。
"""

from __future__ import annotations

import re
from datetime import datetime  # noqa: TC003 —— pydantic 运行时需要
from typing import TYPE_CHECKING, Annotated, Any, Literal

from pydantic import BaseModel, ConfigDict, Field, field_validator

from server.kernel.commands import CommandSpec, QuerySpec
from server.kernel.errors import InvalidRequestError, NotFoundError
from server.kernel.forms import FormField, form_from_model
from server.kernel.gate.ports import EffectClass

if TYPE_CHECKING:
    from collections.abc import Awaitable, Callable

    from server.kernel.commands import Change, CommandContext, CommandResult
    from server.kernel.scope import Scope

SECTION = "matters"
OPEN = "inquiry.open"
CANCEL = "inquiry.cancel"
LIST = "inquiry.list"
MAX_TERMS = 3
MAX_LIST = 50
_FORBID = ConfigDict(extra="forbid")
Term = Annotated[str, Field(min_length=1, max_length=60)]
"""一条搜索词 1–60 字。"""
_SEPARATORS = re.compile(r"[\n,，;；]")
_FORM_OVERRIDES = {
    "terms": FormField("terms", "textarea", {"zh": "搜索词（至多 3 条，一行一条）",
                                             "en": "Search terms (up to 3, one per line)"},
                       required=False),
    "watch_rule": FormField("watch_rule", "text", {
        "zh": "盯着的规则：changed，或 below:阈值、above:阈值",
        "en": "Watch rule: changed, or below:N / above:N"}, required=False),
}
"""表单控件认不出列表与嵌套对象：这两个字段在表单里是一段字，由入参模型拆开。"""


class InquiryNotFound(NotFoundError):  # noqa: N818 —— 名字由契约定
    """没有这件查证（或属于别的主人）。"""

    code = "inquiry_not_found"


class TooManyWatches(InvalidRequestError):  # noqa: N818 —— 名字由契约定
    """同时盯着的已到上限。"""

    code = "too_many_watches"


def _text(zh: str, en: str) -> dict[str, Any]:
    """字段文案。"""
    return {"label": {"zh": zh, "en": en}}


class WatchRuleInput(BaseModel):
    """「盯着」什么算变化：变了、低于、高于。"""

    model_config = _FORBID

    kind: Literal["changed", "below", "above"] = Field(
        "changed", json_schema_extra=_text("什么算变化", "What counts as a change"))
    threshold: float | None = Field(None, json_schema_extra=_text("阈值", "Threshold"))


class OpenInput(BaseModel):
    """开一件查证：查一次，或盯着。"""

    model_config = _FORBID

    question: str = Field(min_length=1, max_length=120,
                          json_schema_extra=_text("要查什么", "What to check"))
    subject: str = Field("", max_length=40, json_schema_extra=_text("对象", "About"))
    aspect: str = Field("", max_length=20, json_schema_extra=_text("哪一面", "Aspect"))
    kind: Literal["once", "watch"] = Field(
        "once", json_schema_extra=_text("查一次还是盯着", "Once or keep watching"))
    terms: list[Term] = Field(default_factory=list, max_length=MAX_TERMS,
                             json_schema_extra=_text("搜索词（至多 3 条）", "Search terms"))
    urgency: Literal["now", "lead"] | None = Field(
        None, json_schema_extra=_text("现在查还是先记成线索", "Now or note it"))
    watch_rule: WatchRuleInput | None = Field(
        None, json_schema_extra=_text("盯着的规则", "Watch rule"))
    until: datetime | None = Field(None, json_schema_extra=_text("盯到什么时候（带时区）",
                                                                      "Watch until"))
    from_lead: str | None = Field(None, max_length=64,
                                  json_schema_extra=_text("接着哪条线索", "From lead"))
    trigger: Literal["owner_asked", "gap"] | None = Field(
        None, json_schema_extra=_text("为什么查", "Why"))
    inline: str | None = Field(None, max_length=64, json_schema_extra=_text(
        "当轮就查（管家内部用，主人不用填）", "Internal: check in this turn"))
    subject_kind: Literal["organization", "person", "matter", ""] = Field(
        "", json_schema_extra=_text("对象类型（内部用）", "Internal: subject kind"))
    background: str | None = Field(None, max_length=64, json_schema_extra=_text(
        "后台自动查（管家内部用，主人不用填）", "Internal: background check"))

    @field_validator("terms", mode="before")
    @classmethod
    def _split_terms(cls, value: Any) -> Any:
        """「更多」的表单交回一段字：按换行、逗号、分号拆成几条，去掉空的。"""
        if isinstance(value, str):
            return [t.strip() for t in _SEPARATORS.split(value) if t.strip()]
        return value

    @field_validator("until")
    @classmethod
    def _aware(cls, value: datetime | None) -> datetime | None:
        """``until`` 要带时区（不然按哪个时区算都会错）。"""
        if value is not None and value.utcoffset() is None:
            raise ValueError("until 必须带时区")
        return value

    @field_validator("watch_rule", mode="before")
    @classmethod
    def _rule_from_form(cls, value: Any) -> Any:
        """表单交回「below:900」这样的一段字：冒号前是规则，后面是阈值。"""
        if isinstance(value, str):
            kind, _, threshold = value.partition(":")
            return {"kind": kind.strip(), "threshold": threshold.strip() or None}
        return value



class CancelInput(BaseModel):
    """取消一件查证（停掉在跑的、撤掉盯着的定时）。"""

    model_config = _FORBID

    inquiry_id: str = Field(min_length=1, max_length=64,
                            json_schema_extra=_text("哪件查证", "Which inquiry"))


class ListParams(BaseModel):
    """``inquiry.list``：按状态、条数，或按 id 取一件。"""

    model_config = _FORBID

    state: Literal["open", "resolved", "shelved", "all"] = "all"
    limit: int = Field(MAX_LIST, ge=1, le=MAX_LIST)
    id: str | None = Field(None, max_length=64)


def spec(name: str, model: type[BaseModel],
         handler: Callable[[Scope, BaseModel, CommandContext], Awaitable[CommandResult]],
         title: tuple[str, str], change: Change) -> CommandSpec:
    """一条本线命令：「更多」的 ``matters`` 一栏、主人地盘、不可撤回。"""
    overrides = {k: v for k, v in _FORM_OVERRIDES.items() if k in model.model_fields}
    return CommandSpec(name=name, input_model=model, handler=handler,
                       form=form_from_model(model, section=SECTION, overrides=overrides),
                       effect=EffectClass.OWNER_DOMAIN, change=change, undoable=False,
                       title={"zh": title[0], "en": title[1]})


def query(handler: Callable[[Scope, BaseModel], Awaitable[Any]]) -> QuerySpec:
    """``inquiry.list``。"""
    return QuerySpec(name=LIST, params_model=ListParams, handler=handler)


__all__ = ["CANCEL", "LIST", "MAX_LIST", "MAX_TERMS", "OPEN", "SECTION", "CancelInput",
           "InquiryNotFound", "ListParams", "OpenInput", "TooManyWatches", "WatchRuleInput",
           "query", "spec"]
