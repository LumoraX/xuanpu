"""通知的领域命令与查询（L11 设计稿第 4 节）：「更多」→ 设置里的手动兜底，与管家共用命令总线。

- ``notify.update_settings``：改晨报时间、静默时段、每天次数、邮件与飞书开关；``OWNER_DOMAIN``、
  ``change="modify"``、``touches={"setting"}``，带 30 天撤回句柄（反向命令是同一条命令带旧值）。
- ``notify.mark_read``：把通知标为已读；只改已读标记，不带撤回句柄（``undoable=False``）。
- 查询 ``notify.list``、``notify.settings``。

第二版推送（N6）生效时：``notify.update_settings`` 的入参换成多一项 ``push_enabled`` 的
``UpdateSettingsInputV2``；设置的对外形状另加 ``push_enabled``、``push_available``、``push_devices``。
不生效时入参、表单与形状逐字同第一版。删订阅的命令与查询在 ``push/forms.py``。

权限、闸门、留痕只在命令总线的 ``dispatch`` 里做一次；这里只写入参模型与处理函数。
"""

from __future__ import annotations

from dataclasses import dataclass, replace
from typing import TYPE_CHECKING, Any, Literal

from pydantic import AwareDatetime, BaseModel, Field

from server.kernel.commands import CommandContext, CommandResult, CommandSpec, QuerySpec
from server.kernel.forms import form_from_model
from server.kernel.gate.ports import EffectClass
from server.kernel.notify.preferences import NotifyPreferences

if TYPE_CHECKING:
    from collections.abc import Callable

    from server.kernel.gate.ports import UndoRegistry
    from server.kernel.notify.inbox import Inbox
    from server.kernel.notify.notifier import OwnerNotifier
    from server.kernel.notify.push.service import WebPush
    from server.kernel.scope import Scope

_HHMM = r"^([01]\d|2[0-3]):[0-5]\d$"


@dataclass(frozen=True)
class NotifyServices:
    """本线命令用到的真实现，组合模块第一次用到时造好。"""

    notifier: OwnerNotifier
    inbox: Inbox
    undo: UndoRegistry
    push: WebPush | None = None


def _label(zh: str, en: str) -> Any:
    """字段文案：中英两种都给全。"""
    return {"label": {"zh": zh, "en": en}}


class UpdateSettingsInput(BaseModel):
    """``notify.update_settings`` 的入参：给了哪项改哪项。"""

    brief_time: str | None = Field(default=None, pattern=_HHMM, json_schema_extra=_label(
        "晨报时间（HH:MM）", "Morning brief time (HH:MM)"))
    quiet_start: str | None = Field(default=None, pattern=_HHMM, json_schema_extra=_label(
        "静默开始（HH:MM）", "Quiet hours start (HH:MM)"))
    quiet_end: str | None = Field(default=None, pattern=_HHMM, json_schema_extra=_label(
        "静默结束（HH:MM）", "Quiet hours end (HH:MM)"))
    daily_limit: int | None = Field(default=None, ge=0, le=20, json_schema_extra=_label(
        "除晨报外每天主动提醒几次（0–20）", "Proactive alerts per day besides the brief (0–20)"))
    email_enabled: bool | None = Field(default=None, json_schema_extra=_label(
        "页面关着时发邮件", "Email me when the page is closed"))
    self_message_enabled: bool | None = Field(default=None, json_schema_extra=_label(
        "发到我自己的飞书", "Send to my own Feishu"))


class UpdateSettingsInputV2(UpdateSettingsInput):
    """第二版推送生效时的 ``notify.update_settings`` 入参：末尾加 ``push_enabled``。"""

    push_enabled: bool | None = Field(default=None, json_schema_extra=_label(
        "页面关着时推送到浏览器", "Push to my browsers when the page is closed"))


class MarkReadInput(BaseModel):
    """``notify.mark_read`` 的入参：一条，或全部未读（二选一）。"""

    notification_id: str | None = Field(default=None, json_schema_extra=_label(
        "通知号", "Notification id"))
    all_unread: bool = Field(default=False, json_schema_extra=_label(
        "全部标为已读", "Mark all as read"))


class ListParams(BaseModel):
    """``notify.list`` 的参数。"""

    state: Literal["delivered", "deferred"] | None = None
    since: AwareDatetime | None = None  # 不带时区的时刻拒收，免得比较时出错
    unread: bool | None = None
    after: str | None = None
    limit: int = Field(default=50, ge=1, le=200)


class NoParams(BaseModel):
    """没有参数的查询。"""


def _prefs_view(prefs: NotifyPreferences, push: WebPush | None) -> dict[str, Any]:
    """设置本身：推送不生效时不含 ``push_enabled``（与第一版逐字相同）。"""
    return prefs.model_dump(exclude=None if push is not None else {"push_enabled"})


async def settings_view(notifier: OwnerNotifier, scope: Scope,
                        push: WebPush | None = None) -> dict[str, Any]:
    """设置的对外形状：六项设置，加发信与飞书可不可用、今天还剩几次；推送生效时另加三个键。"""
    prefs = await notifier.preferences.get(scope)
    view = {**_prefs_view(prefs, push), "email_available": await notifier.email_available(scope),
            "self_message_available": await notifier.self_message_available(scope),
            "remaining_today": await notifier.remaining_today(scope)}
    if push is not None:
        view["push_available"] = push.available()
        view["push_devices"] = await push.devices(scope)
    return view


def _refuse(reason: str, error: str) -> CommandResult:
    """一次被拒的结果：一句话理由加机器可读的错误码。"""
    return CommandResult(ok=False, data={"error": error}, reason=reason)


def _update_settings(services: Callable[[], NotifyServices]) -> Callable[..., Any]:
    """造 ``notify.update_settings`` 的处理函数。"""

    async def handler(scope: Scope, model: Any, ctx: CommandContext) -> CommandResult:
        """合并改动；先登记撤回（旧的全部六项）再写，写失败作废撤回句柄。"""
        inp: UpdateSettingsInput = model
        svc = services()
        changes = inp.model_dump(exclude_none=True)
        if not changes:
            return _refuse("至少要改一项", "nothing_to_change")
        old = await svc.notifier.preferences.get(scope)
        new = NotifyPreferences.model_validate({**old.model_dump(), **changes})
        if (new.self_message_enabled and not old.self_message_enabled
                and not await svc.notifier.self_message_available(scope)):
            return _refuse("还没连飞书，不能打开", "self_message_unavailable")
        undo = await svc.undo.register(scope, command="notify.update_settings",
                                       inverse=_prefs_view(old, svc.push),
                                       summary="恢复原来的通知设置")
        try:
            await svc.notifier.preferences.replace(scope, new)
        except BaseException:
            await svc.undo.discard(scope, undo.undo_id)
            raise
        return CommandResult(ok=True, data=await settings_view(svc.notifier, scope, svc.push),
                             undo=undo)

    return handler


def _mark_read(services: Callable[[], NotifyServices]) -> Callable[..., Any]:
    """造 ``notify.mark_read`` 的处理函数。"""

    async def handler(scope: Scope, model: Any, ctx: CommandContext) -> CommandResult:
        """标一条或全部未读；交回确实变成已读的号。"""
        inp: MarkReadInput = model
        if (inp.notification_id is None) == (not inp.all_unread):
            return _refuse("给一个通知号，或选全部已读（二选一）", "invalid_target")
        ids = None if inp.all_unread else [str(inp.notification_id)]
        changed = await services().inbox.mark_read(scope, ids)
        return CommandResult(ok=True, data={"notification_ids": changed})

    return handler


def commands(services: Callable[[], NotifyServices], *,
             push: bool = False) -> list[CommandSpec]:
    """本线的两条命令；``services`` 在处理函数里才调用；``push`` 是推送生效没有（换入参模型）。"""
    settings_model = UpdateSettingsInputV2 if push else UpdateSettingsInput
    return [
        CommandSpec(
            name="notify.update_settings", input_model=settings_model,
            handler=_update_settings(services),
            form=form_from_model(settings_model, section="settings"),
            effect=EffectClass.OWNER_DOMAIN,
            title={"zh": "改通知设置", "en": "Update notification settings"},
            change="modify", touches=frozenset({"setting"})),
        CommandSpec(
            name="notify.mark_read", input_model=MarkReadInput, handler=_mark_read(services),
            form=replace(form_from_model(MarkReadInput, section="settings"),
                         list_query="notify.list"),
            effect=EffectClass.OWNER_DOMAIN,
            title={"zh": "把通知标为已读", "en": "Mark notifications read"},
            change="modify", undoable=False),
    ]


def queries(services: Callable[[], NotifyServices]) -> list[QuerySpec]:
    """本线的两条查询：``notify.list`` 与 ``notify.settings``。"""

    async def list_query(scope: Scope, params: Any) -> Any:
        """通知列表（新的在前）。"""
        p: ListParams = params
        return await services().inbox.list_page(scope, state=p.state, since=p.since,
                                                unread=p.unread, after=p.after, limit=p.limit)

    async def settings_query(scope: Scope, params: Any) -> Any:
        """设置与可用性。"""
        svc = services()
        return await settings_view(svc.notifier, scope, svc.push)

    return [QuerySpec("notify.list", ListParams, list_query),
            QuerySpec("notify.settings", NoParams, settings_query)]


__all__ = ["ListParams", "MarkReadInput", "NotifyServices", "UpdateSettingsInput",
           "UpdateSettingsInputV2",
           "commands", "queries", "settings_view"]
