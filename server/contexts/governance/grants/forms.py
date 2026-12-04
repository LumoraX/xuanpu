"""长期授权的命令与查询：入参模型、「更多」里 ``grants`` 一栏的表单、``GrantView`` 的 JSON 形状。

六条命令的效应都是 ``OWNER_DOMAIN``、``touches={"grant"}``（外来内容碰授权由闸门 R1 拒）；标题也是
交给闸门的摘要，只写动作，不含对象与范围。``change="create"`` 的两条（``grants.create``、
``grants.propose``）入参里没有授权号：号一律由处理函数生成，不能借「新建」覆盖已有的一条。
入参模型都 ``extra="forbid"``。
"""

from __future__ import annotations

from dataclasses import replace
from datetime import date  # noqa: TC003 —— pydantic 运行时要解析注解
from typing import TYPE_CHECKING, Any, Literal

from pydantic import BaseModel, ConfigDict, Field

from server.contexts.governance.grants.adapters.documents import iso
from server.contexts.governance.grants.domain.wording import action_text, condition_text
from server.kernel.commands import CommandSpec, QuerySpec
from server.kernel.forms import form_from_model
from server.kernel.gate.ports import EffectClass

if TYPE_CHECKING:
    from collections.abc import Awaitable, Callable

    from server.contexts.governance.grants.adapters.documents import GrantRecord
    from server.kernel.commands import Change, CommandContext, CommandResult
    from server.kernel.scope import Scope

SECTION = "grants"
GRANT_REF = "governance.grant"
LIST_QUERY = "grants.list"
OcAction = Literal["outbound.respond_invite", "outbound.send_invite", "outbound.send_mail",
                   "outbound.send_message"]
"""授权能管的动作：N1 的四条对外命令（契约稿第 13.2 节）。"""

_FORBID = ConfigDict(extra="forbid")


def _text(zh: str, en: str) -> dict[str, Any]:
    """字段文案。"""
    return {"label": {"zh": zh, "en": en}}


def _ref(zh: str, en: str) -> dict[str, Any]:
    """指向一条授权的引用控件。"""
    return {"label": {"zh": zh, "en": en}, "ref": GRANT_REF}


class GrantInput(BaseModel):
    """手动给一条长期授权（主人在「更多」里填；授权号由处理函数生成）。"""

    model_config = _FORBID

    actions: list[OcAction] = Field(min_length=1, max_length=6,
                                    json_schema_extra=_text("做什么", "Actions"))
    people: str = Field("", max_length=400,
                        json_schema_extra=_text("对谁（称呼，逗号分隔）", "Who (names, comma-separated)"))
    relation: str | None = Field(None, max_length=60, json_schema_extra=_text(
        "或者按关系（rel. 开头，如 rel.colleague）", "Or by relation (rel.*)"))
    relation_label: str | None = Field(None, max_length=20, json_schema_extra=_text(
        "关系的说法（如「同事」）", "Relation label"))
    no_conflict: bool = Field(False, json_schema_extra=_text("不和已有日程冲突",
                                                             "No calendar clash"))
    working_hours: str | None = Field(None, pattern=r"^\d{2}:\d{2}-\d{2}:\d{2}$",
                                      json_schema_extra=_text("工作时间（09:00-18:00）",
                                                              "Working hours (09:00-18:00)"))
    weekdays: str = Field("1-5", max_length=13, json_schema_extra=_text(
        "哪几天（1-5 或 1,3,5）", "Weekdays (1-5 or 1,3,5)"))
    max_per_week: int | None = Field(None, ge=1, le=50, json_schema_extra=_text(
        "每周至多几次", "At most per week"))
    until: date = Field(json_schema_extra=_text("到哪天", "Until"))
    schedule_kind: Literal["weekly", "monthly", "once"] | None = Field(
        None, json_schema_extra=_text("定期办（每周、每月、一次）", "Repeat"))
    schedule_day: int | None = Field(None, ge=0, le=28, json_schema_extra=_text(
        "周几或几号", "Day of week / month"))
    schedule_at: str | None = Field(None, pattern=r"^\d{2}:\d{2}$",
                                    json_schema_extra=_text("几点（HH:MM）", "At (HH:MM)"))
    schedule_brief: str | None = Field(None, max_length=200, json_schema_extra=_text(
        "到点办什么", "What to do"))
    schedule_on: date | None = Field(None, json_schema_extra=_text("哪天（一次性必填）",
                                                                   "On (once)"))


class ProposeInput(GrantInput):
    """管家复述成卡（主人用它等于自己建一条待确认的）；到期不填默认 90 天。"""

    until: date | None = Field(None, json_schema_extra=_text(  # type: ignore[assignment]
        "到哪天（不填默认 90 天）", "Until (default 90 days)"))
    summary: str | None = Field(None, max_length=200, json_schema_extra=_text(
        "复述（只作参考，卡上写的由范围生成）", "Wording (reference only)"))
    source_message_id: str | None = Field(None, max_length=64, json_schema_extra=_text(
        "出自哪句话", "Source message"))


class GrantTarget(BaseModel):
    """只指一条授权的入参（确认、收回、作废）。"""

    model_config = _FORBID

    grant_id: str = Field(json_schema_extra=_ref("哪条授权", "Grant"))


class ExtendInput(BaseModel):
    """延期：新的到期日（从今天算至多 365 天）。"""

    model_config = _FORBID

    grant_id: str = Field(json_schema_extra=_ref("哪条授权", "Grant"))
    until: date = Field(json_schema_extra=_text("延到哪天", "New end date"))


class ListParams(BaseModel):
    """``grants.list``：按状态列，或只取一条。"""

    model_config = _FORBID

    state: Literal["active", "proposed", "all"] = "all"
    grant_id: str | None = None


class UsesParams(BaseModel):
    """``grants.uses``：一条授权被用到的记录。"""

    model_config = _FORBID

    grant_id: str
    limit: int = Field(50, ge=1, le=200)


def grant_json(rec: GrantRecord) -> dict[str, Any]:
    """``GrantView``（契约稿第 13.1 节）。"""
    g = rec.grant
    schedule = g.scope.schedule
    return {
        "id": g.id, "state": g.state, "summary": g.summary, "effect": g.scope.effect,
        "actions": [{"name": a, "title": action_text(a)} for a in g.scope.actions],
        "counterparty": [{"kind": r.kind, "ref": r.ref, "label": r.label}
                         for r in g.scope.counterparty_rules],
        "conditions": [{"kind": c.kind, "params": dict(c.params), "text": condition_text(c)}
                       for c in g.scope.conditions],
        "until": iso(g.scope.until),
        "schedule": None if schedule is None else {
            "kind": schedule.kind, "at": schedule.at, "day": schedule.day,
            "brief": schedule.brief, "on": schedule.on.isoformat() if schedule.on else None},
        "created_at": iso(g.created_at),
        "confirmed_at": iso(g.confirmed_at) if g.confirmed_at else None,
        "revoked_at": iso(g.revoked_at) if g.revoked_at else None,
        "uses_count": rec.uses_count,
    }


def spec(name: str, model: type[BaseModel],
         handler: Callable[[Scope, BaseModel, CommandContext], Awaitable[CommandResult]],
         title: tuple[str, str], change: Change, *, undoable: bool) -> CommandSpec:
    """一条本线命令：「更多」的长期授权一栏、主人地盘、碰授权。"""
    form = replace(form_from_model(model, section=SECTION), list_query=LIST_QUERY)
    return CommandSpec(name=name, input_model=model, handler=handler, form=form,
                       effect=EffectClass.OWNER_DOMAIN, change=change,
                       touches=frozenset({"grant"}), undoable=undoable,
                       title={"zh": title[0], "en": title[1]})


def query(name: str, model: type[BaseModel],
          handler: Callable[[Scope, BaseModel], Awaitable[Any]]) -> QuerySpec:
    """一条本线查询。"""
    return QuerySpec(name=name, params_model=model, handler=handler)


__all__ = ["GRANT_REF", "LIST_QUERY", "SECTION", "ExtendInput", "GrantInput", "GrantTarget",
           "ListParams", "OcAction", "ProposeInput", "UsesParams", "grant_json", "query", "spec"]
