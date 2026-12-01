"""提醒（「更多」的提醒栏）：设、改、取消，以及到点（设计稿 5.6）。

- 设提醒先排定时器（``agenda.reminder:<id>``，topic ``agenda.reminder``）再写文档：定时器排不上整条失败；
  文档没写成时到点的处理找不到它会跳过。
- 到点：先送一条 ``kind="reminder"``、``urgency="interrupt"``、``proactive=False`` 的通知（主人自己设的
  提醒，不算在每天三次里），再把文档改成 ``fired``（一次性的）或排下一次（重复的）。迟到超过 60 秒的
  正文加「迟了 N 分钟」。电脑合上期间错过了好几次的重复提醒只补最近一次，再排下一个将来的时刻。
"""

from __future__ import annotations

import logging
from dataclasses import replace
from datetime import datetime, timedelta
from typing import TYPE_CHECKING, Any, Literal

from pydantic import Field

from server.contexts.agenda.application.commanding import (
    Input,
    OptionalTime,
    Time,
    Title,
    as_input,
    given,
    iso,
    label_for,
    make_spec,
    with_undo,
)
from server.contexts.agenda.application.commanding import (
    text as _t,  # 入参里有个字段就叫 text，文案助手换个名字
)
from server.contexts.agenda.application.restore import (
    Restored,
    Snapshot,
    put_back,
    restored_emit,
)
from server.contexts.agenda.application.store import AgendaStore, Emit, Put, commit
from server.contexts.agenda.application.views import record_json
from server.contexts.agenda.domain.errors import AgendaRuleError
from server.contexts.agenda.domain.records import (
    ReminderRecord,
    check_timezone,
    check_title,
    new_id,
)
from server.contexts.agenda.domain.timing import reminder_after_fire
from server.contexts.agenda.events import (
    ReminderCancelled,
    ReminderFired,
    ReminderSet,
    ReminderUpdated,
    summary_of,
)
from server.kernel.errors import NotFoundError
from server.kernel.notify.ports import Notification

if TYPE_CHECKING:
    from collections.abc import Mapping

    from pydantic import BaseModel

    from server.contexts.agenda.application.ports import AgendaPorts, PortsFn
    from server.kernel.commands import CommandContext, CommandResult, CommandSpec
    from server.kernel.scope import Label, OwnerId, Scope
    from server.kernel.storage.ports import Document

logger = logging.getLogger(__name__)

REMINDER_TOPIC = "agenda.reminder"
"""提醒定时器的 topic。"""

LATE_NOTICE_SECONDS = 60
"""迟到超过这么多秒，正文才写「迟了 N 分钟」。"""

PAST_GRACE = timedelta(seconds=60)
"""设提醒时容许的「刚刚过去」：手填「现在」时晚几秒不算过去。"""


def _not_past(ports: AgendaPorts, at: datetime) -> None:
    """提醒时间不能已经过去（容许 60 秒）。"""
    if at < ports.clock() - PAST_GRACE:
        raise AgendaRuleError("提醒时间已经过去了")

Repeat = Literal["once", "daily", "weekly"]


def reminder_key(reminder_id: str) -> str:
    """提醒定时器的 key。"""
    return f"{REMINDER_TOPIC}:{reminder_id}"


class SetReminder(Input):
    """``agenda.set_reminder``：与 ``AgendaApi.set_reminder`` 同参（``at``、``text``）。"""

    at: Time = Field(json_schema_extra=_t("时间", "At"))
    text: Title = Field(min_length=1, max_length=500, json_schema_extra=_t("提醒什么", "Text"))
    repeat: Repeat = Field("once", json_schema_extra=_t("重复", "Repeat"))
    timezone: str | None = Field(None, max_length=64, json_schema_extra=_t(
        "时区（缺省用你的）", "Time zone (default: yours)"))
    matter_id: str | None = Field(None, json_schema_extra=_t("事项", "Matter",
                                                             ref="agenda.matter"))
    ref: str | None = Field(None, max_length=300, json_schema_extra=_t("关联条目", "Related item"))


class UpdateReminder(Input):
    """``agenda.update_reminder``：给了的字段才改；改了时间就重新排。"""

    reminder_id: str = Field(min_length=1, json_schema_extra=_t("提醒", "Reminder",
                                                               ref="agenda.reminder"))
    at: OptionalTime = Field(None, json_schema_extra=_t("时间", "At"))
    text: str | None = Field(None, min_length=1, max_length=500,
                             json_schema_extra=_t("提醒什么", "Text"))
    repeat: Repeat | None = Field(None, json_schema_extra=_t("重复", "Repeat"))
    timezone: str | None = Field(None, max_length=64, json_schema_extra=_t("时区", "Time zone"))


class ReminderRef(Input):
    """只指一条提醒的入参。"""

    reminder_id: str = Field(min_length=1, json_schema_extra=_t("提醒", "Reminder",
                                                               ref="agenda.reminder"))


async def _arm(ports: AgendaPorts, scope: Scope, record: ReminderRecord) -> None:
    """排（或改期）这条提醒的定时器。"""
    await ports.scheduler.schedule(scope, key=reminder_key(record.id), at=record.due_at,
                                   topic=REMINDER_TOPIC, payload={"reminder_id": record.id})


def _set_emit(type_: str, record: ReminderRecord, label: Label) -> Emit:
    """``ReminderSet`` / ``ReminderUpdated``。"""
    model = ReminderSet if type_ == "agenda.ReminderSet" else ReminderUpdated
    return Emit(type_, model(reminder_id=record.id, title=summary_of(record.title),
                             due_at=iso(record.due_at) or ""), label)


def _record_changes(changes: dict[str, Any]) -> dict[str, Any]:
    """入参字段名换成记录字段名并校验（``at`` → ``due_at``、``text`` → ``title``）。"""
    for name in list(changes):
        if changes[name] is None:
            raise AgendaRuleError(f"提醒的 {name} 不能清空")
    if "text" in changes:
        changes["title"] = check_title(changes.pop("text"))
    if "at" in changes:
        changes["due_at"] = changes.pop("at")
    if "timezone" in changes:
        check_timezone(changes["timezone"])
    return changes


class ReminderCommands:
    """提醒栏的命令处理函数。"""

    def __init__(self, ports: PortsFn) -> None:
        """注入端口工厂。"""
        self._ports = ports

    async def _get(self, scope: Scope, reminder_id: str) -> Document:
        """取一条提醒；没有抛 ``NotFoundError``。"""
        doc = await AgendaStore(self._ports().storage).get(scope, "reminder", reminder_id)
        if doc is None:
            raise NotFoundError(f"提醒 {reminder_id} 不存在")
        return doc

    async def set(self, scope: Scope, model: BaseModel, ctx: CommandContext) -> CommandResult:
        """设一条提醒；撤回时取消。"""
        x = as_input(SetReminder, model)
        ports, label = self._ports(), label_for(ctx)
        _not_past(ports, x.at)
        zone = x.timezone or (await ports.profiles.profile(scope)).timezone
        record = ReminderRecord(id=new_id("rm"), title=x.text, due_at=x.at,
                                timezone=check_timezone(zone), repeat=x.repeat,
                                status="scheduled", matter_id=x.matter_id, ref=x.ref)
        await _arm(ports, scope, record)
        await commit(ports.storage, scope,
                     puts=[Put("reminder", record.id, record.to_body(), label, None)],
                     emits=[_set_emit("agenda.ReminderSet", record, label)])
        return await with_undo(ports, scope, data={"id": record.id, "item": record_json(record)},
                               inverse="agenda.cancel_reminder",
                               payload={"reminder_id": record.id},
                               summary=f"设提醒「{summary_of(x.text)}」")

    async def update(self, scope: Scope, model: BaseModel,
                     ctx: CommandContext) -> CommandResult:
        """改提醒；改了时间或重复就重新排（状态回到 scheduled）。撤回时改回旧值。"""
        x = as_input(UpdateReminder, model)
        ports = self._ports()
        doc = await self._get(scope, x.reminder_id)
        old = ReminderRecord.from_body(doc.id, doc.body)
        changes = _record_changes(given(x, skip=frozenset({"reminder_id"})))
        new = replace(old, **changes)
        rearm = bool({"due_at", "repeat", "timezone"} & changes.keys())
        if rearm and old.status == "cancelled":
            raise AgendaRuleError("这条提醒已经取消了：要恢复请撤回那次取消，或重新设一条")
        if "due_at" in changes:
            _not_past(ports, changes["due_at"])
        if rearm:
            new = replace(new, status="scheduled")
        await commit(ports.storage, scope,
                     puts=[Put("reminder", new.id, new.to_body(), doc.label, doc.version)],
                     emits=[_set_emit("agenda.ReminderUpdated", new, doc.label)])
        if rearm:
            # 提交之后再改期：提交失败时定时器仍对着旧时间，与文档一致
            await _arm(ports, scope, new)
        inverse: dict[str, Any] = {"reminder_id": old.id}
        for name, field in (("at", "due_at"), ("text", "title"), ("repeat", "repeat"),
                            ("timezone", "timezone")):
            if field in changes:
                inverse[name] = iso(old.due_at) if field == "due_at" else getattr(old, field)
        return await with_undo(ports, scope, data={"id": new.id, "item": record_json(new)},
                               inverse="agenda.update_reminder", payload=inverse,
                               summary=f"修改提醒「{summary_of(new.title)}」")

    async def cancel(self, scope: Scope, model: BaseModel,
                     ctx: CommandContext) -> CommandResult:
        """取消提醒（停掉定时器）；撤回时用快照恢复并重新排。"""
        ports = self._ports()
        doc = await self._get(scope, as_input(ReminderRef, model).reminder_id)
        snapshot = Snapshot("local", dict(doc.body), doc.label.trust)
        record = replace(ReminderRecord.from_body(doc.id, doc.body), status="cancelled")
        await commit(ports.storage, scope,
                     puts=[Put("reminder", record.id, record.to_body(), doc.label, doc.version)],
                     emits=[Emit("agenda.ReminderCancelled",
                                 ReminderCancelled(reminder_id=record.id), doc.label)])
        # 先提交再取消定时器：提交失败时定时器还在；多出来的到点会因为已取消而跳过
        await ports.scheduler.cancel(scope, key=reminder_key(record.id))
        return await with_undo(ports, scope, data={"id": record.id, "item": record_json(record)},
                               inverse="agenda.restore_item",
                               payload={"kind": "reminder", "item_id": record.id,
                                        "snapshot": snapshot.to_text()},
                               summary=f"取消提醒「{summary_of(record.title)}」")


async def restore_reminder(ports: AgendaPorts, scope: Scope, item_id: str, snapshot: Snapshot,
                           label: Label) -> Restored:
    """恢复一条提醒：放回原样，还在排着的重新排定时器。"""
    record = ReminderRecord.from_body(item_id, snapshot.body)
    if record.status == "scheduled":
        await _arm(ports, scope, record)
    await put_back(ports, scope, "reminder", item_id, record.to_body(), label,
                   [restored_emit("reminder", item_id, label)])
    return Restored(item_id, record_json(record), "agenda.cancel_reminder",
                    {"reminder_id": item_id})


async def on_reminder_timer(ports: AgendaPorts, owner_id: OwnerId, payload: Mapping[str, Any],
                            late_by_seconds: float) -> None:
    """提醒到点：送通知，再改文档（一次性的标 fired，重复的排下一次）。"""
    scope = await ports.issuer.system(owner_id, actor_id="agenda.timers")
    doc = await AgendaStore(ports.storage).get(scope, "reminder", str(payload["reminder_id"]))
    if doc is None or doc.body["status"] != "scheduled":
        logger.info("提醒到点，但 %s 已不在或不是排着的，跳过", payload["reminder_id"])
        return
    record = ReminderRecord.from_body(doc.id, doc.body)
    fired_at = ports.clock()
    if fired_at < record.due_at:
        # 定时器比文档里的时间早（改期之后留下的旧定时）：等文档里的那个时间再响
        logger.info("提醒 %s 的定时早于它现在的时间（迟到 %.0f 秒的旧定时），跳过", record.id,
                    late_by_seconds)
        return
    this, upcoming = reminder_after_fire(record.due_at, record.timezone, record.repeat, fired_at)
    late = (fired_at - this).total_seconds()
    body = record.title
    if late > LATE_NOTICE_SECONDS:
        body += f"（迟了 {int(late // 60)} 分钟）"
    await ports.notifier.notify(scope, Notification(
        kind="reminder", urgency="interrupt", title=record.title, body=body, ref=record.id,
        proactive=False))
    updated = replace(record, status="fired") if upcoming is None \
        else replace(record, due_at=upcoming)
    fired = ReminderFired(reminder_id=record.id, title=summary_of(record.title),
                          due_at=iso(this) or "", late_by_seconds=late)
    await commit(ports.storage, scope,
                 puts=[Put("reminder", record.id, updated.to_body(), doc.label, doc.version)],
                 emits=[Emit("agenda.ReminderFired", fired, doc.label)])
    if upcoming is not None:
        await _arm(ports, scope, updated)


def specs(ports: PortsFn) -> list[CommandSpec]:
    """提醒栏的三条命令。"""
    c = ReminderCommands(ports)
    common: dict[str, Any] = {"section": "reminders", "list_query": "agenda.list_reminders"}
    return [
        make_spec("agenda.set_reminder", SetReminder, c.set, title=("设提醒", "Set reminder"),
                  change="create", **common),
        make_spec("agenda.update_reminder", UpdateReminder, c.update,
                  title=("修改提醒", "Edit reminder"), change="modify", **common),
        make_spec("agenda.cancel_reminder", ReminderRef, c.cancel,
                  title=("取消提醒", "Cancel reminder"), change="modify", **common),
    ]


__all__ = ["REMINDER_TOPIC", "ReminderCommands", "ReminderRef", "SetReminder", "UpdateReminder",
           "on_reminder_timer", "reminder_key", "restore_reminder", "specs"]
