"""久不回的命令与查询：入参模型、「更多」``settings`` 一栏的表单（契约稿第 13.2 节）。

两条命令的效应都是 ``OWNER_DOMAIN``：

- ``silence.update_settings``：``modify``、``touches={"setting"}``（外来内容改设置由闸门 R1 拒），可撤回；
- ``silence.hold``：``create``、不碰受保护对象（碰过外来内容的一轮里主人说「先别发」也要拦得住；它只会
  让事情更保守），不可撤回。
入参模型都 ``extra="forbid"``。
"""

from __future__ import annotations

from typing import TYPE_CHECKING, Any, Literal

from pydantic import BaseModel, ConfigDict, Field

from server.contexts.governance.silence.domain.settings import MAX_HOURS, MIN_HOURS
from server.contexts.governance.silence.domain.watch import HOLD_REASON_MAX
from server.kernel.commands import CommandSpec, QuerySpec
from server.kernel.forms import form_from_model
from server.kernel.gate.ports import EffectClass

if TYPE_CHECKING:
    from collections.abc import Awaitable, Callable

    from server.kernel.commands import Change, CommandContext, CommandResult
    from server.kernel.gate.ports import Protected
    from server.kernel.scope import Scope

SECTION = "settings"
UPDATE = "silence.update_settings"
HOLD = "silence.hold"
SETTINGS_QUERY = "silence.settings"
WATCHES_QUERY = "silence.watches"
_FORBID = ConfigDict(extra="forbid")


def _text(zh: str, en: str) -> dict[str, Any]:
    """字段文案。"""
    return {"label": {"zh": zh, "en": en}}


class SettingsInput(BaseModel):
    """改久不回的设置：开关与等几小时（不填的不改）。"""

    model_config = _FORBID

    enabled: bool | None = Field(None, json_schema_extra=_text(
        "主人久不回时由管家判断做不做", "Let the butler decide when you don't reply"))
    hours: int | None = Field(None, ge=MIN_HOURS, le=MAX_HOURS, json_schema_extra=_text(
        "等多少小时（1–168）", "Hours to wait (1–168)"))


class HoldInput(BaseModel):
    """一件在等的事到点也别自己办，一直等主人定。"""

    model_config = _FORBID

    decision_id: str = Field(min_length=1, max_length=64,
                             json_schema_extra=_text("哪件在等的事", "Pending item"))
    reason: str = Field(min_length=1, max_length=HOLD_REASON_MAX,
                        json_schema_extra=_text("为什么先别办", "Why hold it"))


class SettingsParams(BaseModel):
    """``silence.settings``：没有参数。"""

    model_config = _FORBID


class WatchesParams(BaseModel):
    """``silence.watches``：只看在等的，或全部。"""

    model_config = _FORBID

    state: Literal["waiting", "all"] = "waiting"


def spec(name: str, model: type[BaseModel],
         handler: Callable[[Scope, BaseModel, CommandContext], Awaitable[CommandResult]],
         title: tuple[str, str], change: Change, *, undoable: bool,
         touches: frozenset[Protected]) -> CommandSpec:
    """一条本线命令：「更多」的设置一栏、主人地盘。"""
    return CommandSpec(name=name, input_model=model, handler=handler,
                       form=form_from_model(model, section=SECTION),
                       effect=EffectClass.OWNER_DOMAIN, change=change, touches=touches,
                       undoable=undoable, title={"zh": title[0], "en": title[1]})


def query(name: str, model: type[BaseModel],
          handler: Callable[[Scope, BaseModel], Awaitable[Any]]) -> QuerySpec:
    """一条本线查询。"""
    return QuerySpec(name=name, params_model=model, handler=handler)


__all__ = ["HOLD", "SECTION", "SETTINGS_QUERY", "UPDATE", "WATCHES_QUERY", "HoldInput",
           "SettingsInput", "SettingsParams", "WatchesParams", "query", "spec"]
