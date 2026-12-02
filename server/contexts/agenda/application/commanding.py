"""事务命令的公共助手：入参基类与字段写法、登记、标签、撤回、拒绝的结果形状。

事务的命令一律是 ``OWNER_DOMAIN``（主人自己地盘里的改动，直接办、可撤回）；表单由入参模型导出，
字段文案中英都写在 ``json_schema_extra`` 里。命令名与入参跟 ``AgendaApi`` 的方法同名同参，
成功时 ``data["id"]`` 是条目的引用。
"""

from __future__ import annotations

from dataclasses import replace
from datetime import UTC, datetime
from typing import TYPE_CHECKING, Annotated, Any, Literal

from pydantic import AfterValidator, BaseModel, ConfigDict

from server.contexts.agenda.domain.records import check_title, weakest_label
from server.kernel.commands import CommandResult, CommandSpec
from server.kernel.forms import form_from_model
from server.kernel.gate.ports import EffectClass

if TYPE_CHECKING:
    from collections.abc import Awaitable, Callable, Mapping

    from server.contexts.agenda.application.ports import AgendaPorts
    from server.kernel.commands import Change, CommandContext
    from server.kernel.forms import FormField
    from server.kernel.scope import Label, Scope

Section = Literal["matters", "todos", "calendar", "reminders"]
"""事务在「更多」里占的四栏。"""

type Handler = Callable[[Scope, BaseModel, CommandContext], Awaitable[CommandResult]]
"""命令处理函数。"""


class Input(BaseModel):
    """事务命令入参的基类：多出字段报错。"""

    model_config = ConfigDict(extra="forbid")


def text(zh: str, en: str, **extra: Any) -> dict[str, Any]:
    """字段的 ``json_schema_extra``：中英文案，另可加 ``multiline``、``ref`` 等。"""
    return {"label": {"zh": zh, "en": en}, **extra}


def aware(value: datetime | None) -> datetime | None:
    """入参模型的时间校验：必须带时区（不带的抛 ``ValueError``，表单与管家一样被拒）。"""
    if value is not None and value.utcoffset() is None:
        raise ValueError("时间必须带时区")
    return value


Time = Annotated[datetime, AfterValidator(aware)]
"""带时区的时间字段（表单里是 datetime 控件）。"""

OptionalTime = Annotated[datetime | None, AfterValidator(aware)]
"""可空的带时区时间字段。"""

Title = Annotated[str, AfterValidator(check_title)]
"""标题字段：1–500 字且不全是空白。"""


def iso(value: datetime | None) -> str | None:
    """时间的 JSON 形状：UTC ISO 字符串；None 原样。"""
    return None if value is None else value.astimezone(UTC).isoformat()


def given(model: BaseModel, *, skip: frozenset[str]) -> dict[str, Any]:
    """更新类入参里调用方给了的字段（``None`` 也算给了，表示清空）；``skip`` 是标识字段。"""
    return {name: getattr(model, name) for name in model.model_fields_set if name not in skip}


def as_input[M: BaseModel](model_type: type[M], model: BaseModel) -> M:
    """处理函数收到的入参还原成具体模型；对不上是登记写错了，抛 ``TypeError``。"""
    if not isinstance(model, model_type):
        raise TypeError(f"入参应是 {model_type.__name__}，收到 {type(model).__name__}")
    return model


def make_spec(name: str, model: type[BaseModel], handler: Handler, *, section: Section,
              title: tuple[str, str], change: Change, list_query: str | None = None,
              undoable: bool = True,
              overrides: Mapping[str, FormField] | None = None) -> CommandSpec:
    """登记一条事务命令：``OWNER_DOMAIN``，表单由入参模型导出并挂上这一栏的列表查询。"""
    form = replace(form_from_model(model, section=section, overrides=overrides or {}),
                   list_query=list_query)
    return CommandSpec(name=name, input_model=model, handler=handler, form=form,
                       effect=EffectClass.OWNER_DOMAIN, title={"zh": title[0], "en": title[1]},
                       change=change, undoable=undoable)


def label_for(ctx: CommandContext) -> Label:
    """新记录的标签：这次用到的数据里最弱的信任（含外部内容的新建标 ``external``、待核实）。"""
    return weakest_label(ctx.labels)


async def with_undo(ports: AgendaPorts, scope: Scope, *, data: dict[str, Any], inverse: str,
                    payload: Mapping[str, Any], summary: str) -> CommandResult:
    """办成了：登记反向命令（30 天内可撤回），交回带撤回句柄的结果。"""
    handle = await ports.undo.register(scope, command=inverse, inverse=payload, summary=summary)
    return CommandResult(ok=True, data=data, undo=handle)


def refused(reason: str, **data: Any) -> CommandResult:
    """不办：给主人看的一句话；``data`` 里写明为什么（如 ``refused="others"``）。"""
    return CommandResult(ok=False, data=dict(data), reason=reason)


def unwritable(source_id: str) -> CommandResult:
    """正本那边这次写不进去（改、删外部条目时；不存本地，主人稍后再试）。"""
    return refused(f"{source_id} 那边暂时写不进去，稍后再试", refused="unwritable",
                   source_id=source_id)


__all__ = [
    "Handler",
    "Input",
    "OptionalTime",
    "Time",
    "Title",
    "Section",
    "as_input",
    "aware",
    "given",
    "iso",
    "label_for",
    "make_spec",
    "refused",
    "text",
    "unwritable",
    "with_undo",
]
