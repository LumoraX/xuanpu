"""日程的命令（「更多」的日程栏）：新建、修改、删除，以及删除的恢复。

- 新建按正本规则（``sync.create_or_park``）。带了主人以外的参与人：不建这条，改建一条只有主人的
  占位日程「（待约）……」并拟一份邀请草稿，由主人自己发（设计稿 5.3）。
- 改、删外部日程前先看有没有别人、组织者是不是主人；有别人就拒绝、不调来源，改的时候拟一份改期草稿。
- 新建与修改的结果带 ``data["conflicts"]``（牵涉这条的撞车），``EventScheduled/EventUpdated``
  也带上；怎么跟主人说由管家定。
- 删掉占位日程时，它占着的那份草稿一并标为丢弃；恢复占位时草稿改回 ``drafted``。
"""

from __future__ import annotations

from dataclasses import dataclass, replace
from datetime import datetime
from typing import TYPE_CHECKING, Any

from pydantic import Field, field_validator, model_validator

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
    refused,
    text,
    unwritable,
    with_undo,
)
from server.contexts.agenda.application.invitation_commands import (
    draft,
    draft_writes,
    join_attendees,
    status_change,
)
from server.contexts.agenda.application.reader import AgendaReader
from server.contexts.agenda.application.restore import (
    Restored,
    Snapshot,
    put_back,
    restored_emit,
)
from server.contexts.agenda.application.sources import WriteFailure, gateway_for
from server.contexts.agenda.application.store import Delete, Emit, Put, commit
from server.contexts.agenda.application.sync import (
    create_or_park,
    link_put,
    owner_timezone,
    resettle,
    sync_key,
)
from server.contexts.agenda.application.views import (
    conflict_json,
    event_from_external,
    event_view_of,
)
from server.contexts.agenda.domain.errors import AgendaRuleError
from server.contexts.agenda.domain.participants import others, split_attendees
from server.contexts.agenda.domain.records import (
    TITLE_MAX,
    EventRecord,
    check_description,
    check_span,
    check_timezone,
    check_title,
    external_ref,
    new_id,
)
from server.contexts.agenda.events import (
    ConflictRef,
    EventCancelled,
    EventScheduled,
    EventUpdated,
    summary_of,
)
from server.kernel.commands import CommandResult
from server.kernel.connectors.sources import EventPatch
from server.kernel.errors import NotFoundError

if TYPE_CHECKING:
    from collections.abc import Callable

    from pydantic import BaseModel

    from server.contexts.agenda.api import Conflict
    from server.contexts.agenda.application.ports import AgendaPorts, PortsFn
    from server.kernel.commands import CommandContext, CommandSpec
    from server.kernel.connectors.sources import ExternalEvent
    from server.kernel.scope import Label, Scope
    from server.kernel.storage.ports import Document

HOLD_PREFIX = "（待约）"
"""占位日程的标题前缀。"""

_OTHERS = "这条日程有别人参与，第一版不替你改，改期邀请已拟好，请你自己发"
_OTHERS_DELETE = "这条日程有别人参与，第一版不替你删，请在原处取消"


class CreateEvent(Input):
    """``agenda.create_event``：与 ``AgendaApi.create_event`` 同参。"""

    title: Title = Field(min_length=1, max_length=500, json_schema_extra=text("标题", "Title"))
    start: Time = Field(json_schema_extra=text("开始", "Start"))
    end: Time = Field(json_schema_extra=text("结束", "End"))
    description: str = Field("", max_length=20_000,
                             json_schema_extra=text("描述", "Description", multiline=True))
    timezone: str | None = Field(None, max_length=64, json_schema_extra=text("时区", "Time zone"))
    all_day: bool = Field(False, json_schema_extra=text("全天", "All day"))
    matter_id: str | None = Field(None, json_schema_extra=text("事项", "Matter",
                                                               ref="agenda.matter"))
    attendees: str = Field("", max_length=5_000, json_schema_extra=text(
        "参与人（逗号分隔）", "Attendees (comma separated)"))
    source: str = Field("owner", max_length=64, json_schema_extra=text("来源", "Source"))

    _join = field_validator("attendees", mode="before")(join_attendees)

    @model_validator(mode="after")
    def _check(self) -> CreateEvent:
        """结束晚于开始；时区认得。"""
        check_span(self.start, self.end)
        if self.timezone is not None:
            check_timezone(self.timezone)
        return self


class UpdateEvent(Input):
    """``agenda.update_event``：给了的字段才改。"""

    event_id: str = Field(min_length=1, json_schema_extra=text("日程", "Event",
                                                              ref="agenda.event"))
    title: str | None = Field(None, min_length=1, max_length=500,
                                json_schema_extra=text("标题", "Title"))
    start: OptionalTime = Field(None, json_schema_extra=text("开始", "Start"))
    end: OptionalTime = Field(None, json_schema_extra=text("结束", "End"))
    description: str | None = Field(None, max_length=20_000, json_schema_extra=text(
        "描述", "Description", multiline=True))
    attendees: str | None = Field(None, max_length=5_000, json_schema_extra=text(
        "参与人（逗号分隔）", "Attendees (comma separated)"))

    _join = field_validator("attendees", mode="before")(join_attendees)


class EventRef(Input):
    """只指一条日程的入参。"""

    event_id: str = Field(min_length=1, json_schema_extra=text("日程", "Event",
                                                              ref="agenda.event"))


@dataclass(frozen=True)
class _Local:
    """本地的一条日程。"""

    doc: Document
    record: EventRecord


@dataclass(frozen=True)
class _Remote:
    """正本那边的一条日程（与本地的链接，若有）。"""

    ref: str
    event: ExternalEvent
    link: Document | None

    @property
    def label(self) -> Label:
        """玄圃建的取链接上的标签，否则取读来的（外部内容）。"""
        return self.link.label if self.link is not None else self.event.label


def _refs(conflicts: list[Conflict], old: str, new: str) -> list[Conflict]:
    """把撞车里的占位引用换成落定后的引用（写进正本后才知道外部引用）。"""
    return [replace(c, first_ref=new if c.first_ref == old else c.first_ref,
                    second_ref=new if c.second_ref == old else c.second_ref)
            for c in conflicts]


def _scheduled(type_: str, ref: str, title: str, start: datetime, end: datetime,
               source_id: str | None, conflicts: list[Conflict], label: Label) -> Emit:
    """``EventScheduled`` / ``EventUpdated``：带这次发现的撞车。"""
    model = EventScheduled if type_ == "agenda.EventScheduled" else EventUpdated
    payload = model(event_id=ref, title=summary_of(title), start=iso(start) or "",
                    end=iso(end) or "", source_id=source_id,
                    conflicts=[ConflictRef.of(c) for c in conflicts])
    return Emit(type_, payload, label)


def _cancelled(ref: str, title: str, source_id: str | None, label: Label) -> Emit:
    """``EventCancelled``。"""
    return Emit("agenda.EventCancelled", EventCancelled(event_id=ref, title=summary_of(title),
                                                        source_id=source_id), label)


def _changes(x: UpdateEvent) -> dict[str, Any]:
    """改日程给了的字段（标题、起止不能清空；描述清空记成空字符串）。"""
    changes = given(x, skip=frozenset({"event_id"}))
    for name in ("title", "start", "end"):
        if name in changes and changes[name] is None:
            raise AgendaRuleError(f"日程的 {name} 不能清空")
    if "title" in changes:
        check_title(changes["title"])
    if "description" in changes:
        changes["description"] = check_description(changes["description"] or "")
    if "attendees" in changes:
        changes["attendees"] = split_attendees(changes["attendees"] or "")
    return changes


class EventCommands:
    """日程栏的命令处理函数。"""

    def __init__(self, ports: PortsFn) -> None:
        """注入端口工厂。"""
        self._ports = ports
        self._reader = AgendaReader(ports)

    async def _others(self, scope: Scope, attendees: tuple[str, ...]) -> tuple[str, ...]:
        """参与人里除主人自己以外的那些。"""
        profile = await self._ports().profiles.profile(scope)
        return others(attendees, email=profile.email, display_name=profile.display_name)

    async def _target(self, scope: Scope, ref: str) -> _Local | _Remote:
        """认出一条日程：本地文档，或正本那边的条目。"""
        ports = self._ports()
        found = await self._reader.resolve(scope, "event", ref)
        if found.local is not None:
            return _Local(found.local, EventRecord.from_body(found.local.id, found.local.body))
        if found.source_id is None or found.external_id is None:
            raise NotFoundError(f"日程 {ref} 不存在")
        event = await gateway_for(ports).find_event(scope, found.source_id, found.external_id)
        return _Remote(external_ref(found.source_id, found.external_id), event, found.link)

    # ---- 新建 ----

    async def create(self, scope: Scope, model: BaseModel,
                     ctx: CommandContext) -> CommandResult:
        """新建日程；带了别人就改成占位加邀请草稿（与占位同一事务提交）。"""
        x = as_input(CreateEvent, model)
        label = label_for(ctx)
        people = split_attendees(x.attendees)
        guests = await self._others(scope, people)
        invitation_id = new_id("iv") if guests else None
        title = HOLD_PREFIX + x.title[:TITLE_MAX - len(HOLD_PREFIX)] if guests else x.title
        record = EventRecord(
            id=new_id("ev"), title=title, description=x.description, start=x.start, end=x.end,
            timezone=x.timezone, all_day=x.all_day, matter_id=x.matter_id,
            hold_for=invitation_id, attendees=() if guests else people, source=x.source,
            sync="local", target_source=None, attempts=0, last_error_code=None)

        def invitation(ref: str) -> list[Emit | Put]:
            """占位日程的邀请草稿：指向落定后的占位引用。"""
            if invitation_id is None:
                return []
            _, put, emit = draft_writes(
                title=x.title, attendees=guests, start=x.start, end=x.end,
                body=f"邀请：{x.title}", hold_event_ref=ref, label=label,
                invitation_id=invitation_id)
            return [put, emit]

        ref, view, conflicts = await self._place(scope, record, label, invitation)
        data: dict[str, Any] = {"id": ref, "item": view,
                                "conflicts": [conflict_json(c) for c in conflicts]}
        if invitation_id is not None:
            data.update(invitation_id=invitation_id, message="邀请拟好了，请你自己发")
        return await with_undo(self._ports(), scope, data=data, inverse="agenda.delete_event",
                               payload={"event_id": ref},
                               summary=f"新建日程「{summary_of(record.title)}」")

    async def _place(self, scope: Scope, record: EventRecord, label: Label,
                     extra: Callable[[str], list[Emit | Put]],
                     ) -> tuple[str, dict[str, Any], list[Conflict]]:
        """按正本规则写下一条日程（``extra`` 是同一事务里附带的写入），返回（引用、视图、撞车）。"""
        found = [] if record.all_day else await self._reader.conflicts_with(
            scope, record.id, record.start, record.end)
        placed = await create_or_park(
            self._ports(), scope, record=record, label=label,
            emits=lambda ref, sid: [_scheduled("agenda.EventScheduled", ref, record.title,
                                               record.start, record.end, sid,
                                               _refs(found, record.id, ref), label),
                                    *extra(ref)])
        if placed.failure is not None:
            record = replace(record, sync="pending_push", target_source=placed.failure.source_id)
        view = event_view_of(record, ref=placed.ref, source_id=placed.source_id,
                             label=label)
        return placed.ref, view.as_json(), _refs(found, record.id, placed.ref)

    # ---- 修改 ----

    async def update(self, scope: Scope, model: BaseModel,
                     ctx: CommandContext) -> CommandResult:
        """改给了的字段；撤回时改回旧值。"""
        x = as_input(UpdateEvent, model)
        changes = _changes(x)
        target = await self._target(scope, x.event_id)
        if isinstance(target, _Local):
            return await self._update_local(scope, target, changes, label_for(ctx))
        return await self._update_remote(scope, target, changes, label_for(ctx))

    async def _draft_refusal(self, scope: Scope, *, title: str, guests: tuple[str, ...],
                             start: datetime, end: datetime, body: str, hold_event_ref: str,
                             label: Label) -> CommandResult:
        """有别人参与：不改，拟一份改期草稿；拒绝的结果也带撤回句柄（撤回即丢弃这份草稿）。"""
        ports = self._ports()
        invitation = await draft(ports, scope, title=title, attendees=guests, start=start,
                                 end=end, body=body, hold_event_ref=hold_event_ref, label=label)
        handle = await ports.undo.register(scope, command="agenda.discard_invitation",
                                           inverse={"invitation_id": invitation.id},
                                           summary="丢弃改期邀请草稿")
        return CommandResult(ok=False, data={"refused": "others",
                                             "invitation_id": invitation.id},
                             undo=handle, reason=_OTHERS)

    async def _update_local(self, scope: Scope, target: _Local, changes: dict[str, Any],
                            label: Label) -> CommandResult:
        """改本地日程的文档；改成带了别人就拒绝并拟改期草稿。"""
        ports, old = self._ports(), target.record
        new = replace(old, **changes)
        check_span(new.start, new.end)
        guests = await self._others(scope, new.attendees)
        if guests:
            return await self._draft_refusal(scope, title=new.title, guests=guests,
                                             start=new.start, end=new.end,
                                             body=f"改期：{new.title}", hold_event_ref=old.id,
                                             label=label)
        found = [] if new.all_day else await self._reader.conflicts_with(
            scope, old.id, new.start, new.end)
        await commit(ports.storage, scope,
                     puts=[Put("event", old.id, new.to_body(), target.doc.label,
                               target.doc.version)],
                     emits=[_scheduled("agenda.EventUpdated", old.id, new.title, new.start,
                                       new.end, None, found, target.doc.label)])
        view = event_view_of(new, ref=old.id, source_id=None, label=target.doc.label)
        return await with_undo(ports, scope, data={
            "id": old.id, "item": view.as_json(), "conflicts": [conflict_json(c) for c in found]},
            inverse="agenda.update_event", payload=_old_values(old, changes),
            summary=f"修改日程「{summary_of(new.title)}」")

    async def _update_remote(self, scope: Scope, target: _Remote, changes: dict[str, Any],
                             label: Label) -> CommandResult:
        """改正本那边的日程：只改主人一个人的（有别人就拟改期草稿、不调来源）；标题、起止与描述
        写进来源，描述也记在本地链接上（来源交回的日程不带描述，视图从链接取）。"""
        old = target.event
        start, end = changes.get("start", old.start), changes.get("end", old.end)
        check_span(start, end)
        guests = await self._others(scope, (*old.attendees, *changes.get("attendees", ())))
        if guests:
            return await self._draft_refusal(
                scope, title=changes.get("title", old.title), guests=guests, start=start,
                end=end, body=f"改期：{old.title}", hold_event_ref=target.ref, label=label)
        if not old.organizer_is_owner:
            return refused("这条日程不是你发起的，第一版不替你改，请在原处改",
                           refused="others")
        if "attendees" in changes:
            raise AgendaRuleError("外部日程第一版不改参与人")
        written = await self._write_remote(scope, target, changes)
        if isinstance(written, WriteFailure):
            return unwritable(old.source_id)
        return await self._after_remote_update(scope, target, written, changes, label)

    async def _write_remote(self, scope: Scope, target: _Remote,
                            changes: dict[str, Any]) -> ExternalEvent | WriteFailure:
        """标题、起止与描述写进来源（描述同时记在本地链接上）；都没改就不调来源。

        起止都给了时带上时区：链接上记着的，没有就取主人的。
        """
        old = target.event
        if not {"title", "start", "end", "description"} & changes.keys():
            return old
        timezone: str | None = None
        if {"start", "end"} <= changes.keys():
            linked = None if target.link is None else target.link.body.get("timezone")
            timezone = linked or await owner_timezone(self._ports(), scope)
        patch = EventPatch(title=changes.get("title"), start=changes.get("start"),
                           end=changes.get("end"), notes=changes.get("description"),
                           timezone=timezone)
        gateway = gateway_for(self._ports())
        return await gateway.write(old.source_id, lambda: gateway.calendar(
            old.source_id).update_event(scope, old.external_id, patch))

    async def _after_remote_update(self, scope: Scope, target: _Remote, written: ExternalEvent,
                                   changes: dict[str, Any], label: Label) -> CommandResult:
        """来源改好之后：链接上记描述、发 ``EventUpdated``、交回撤回到旧值的句柄。"""
        ports, old = self._ports(), target.event
        found = [] if written.all_day else await self._reader.conflicts_with(
            scope, target.ref, written.start, written.end)
        put = link_put(ref=target.ref, kind="event", source_id=old.source_id,
                       external_id=old.external_id, link=target.link, changes=changes,
                       label=label)
        await commit(ports.storage, scope, puts=[] if put is None else [put], emits=[_scheduled(
            "agenda.EventUpdated", target.ref, written.title, written.start, written.end,
            written.source_id, found, target.label)])
        link = target.link if put is None else await ports.storage.documents.get(
            scope, "agenda.link", target.ref)
        inverse: dict[str, Any] = {"event_id": target.ref}
        for k in ("title", "start", "end"):
            if k in changes:
                inverse[k] = iso(getattr(old, k)) if k != "title" else old.title
        if "description" in changes:
            inverse["description"] = "" if target.link is None \
                else target.link.body["description"]
        return await with_undo(ports, scope, data={
            "id": target.ref, "item": event_from_external(written, link).as_json(),
            "conflicts": [conflict_json(c) for c in found]},
            inverse="agenda.update_event", payload=inverse,
            summary=f"修改日程「{summary_of(written.title)}」")

    # ---- 删除与恢复 ----

    async def delete(self, scope: Scope, model: BaseModel,
                     ctx: CommandContext) -> CommandResult:
        """真删；占位日程连带丢弃它的草稿；撤回时用快照恢复。"""
        target = await self._target(scope, as_input(EventRef, model).event_id)
        if isinstance(target, _Local):
            ref, title, snapshot = await self._delete_local(scope, target)
        else:
            if await self._others(scope, target.event.attendees) \
                    or not target.event.organizer_is_owner:
                return refused(_OTHERS_DELETE, refused="others")
            outcome = await self._delete_remote(scope, target)
            if isinstance(outcome, WriteFailure):
                return unwritable(outcome.source_id)
            ref, title, snapshot = outcome
        return await with_undo(self._ports(), scope, data={"id": ref},
                               inverse="agenda.restore_item",
                               payload={"kind": "event", "item_id": ref,
                                        "snapshot": snapshot.to_text()},
                               summary=f"删除日程「{summary_of(title)}」")

    async def _delete_local(self, scope: Scope,
                            target: _Local) -> tuple[str, str, Snapshot]:
        """删本地日程（在等写进正本的取消重试）。"""
        ports, record, doc = self._ports(), target.record, target.doc
        puts, emits = ([], []) if record.hold_for is None else await status_change(
            ports, scope, record.hold_for, "discarded")
        await commit(ports.storage, scope, deletes=[Delete("event", record.id, doc.version)],
                     puts=puts, emits=[_cancelled(record.id, record.title, None, doc.label),
                                       *emits])
        if record.sync == "pending_push":
            await ports.scheduler.cancel(scope, key=sync_key(record.id))
        return record.id, record.title, Snapshot("local", dict(doc.body), doc.label.trust)

    async def _delete_remote(self, scope: Scope,
                             target: _Remote) -> tuple[str, str, Snapshot] | WriteFailure:
        """在来源那边删，并删掉本地链接。"""
        ports, event = self._ports(), target.event
        gateway = gateway_for(ports)
        written = await gateway.write(event.source_id, lambda: gateway.calendar(
            event.source_id).delete_event(scope, event.external_id))
        if isinstance(written, WriteFailure):
            return written
        link = target.link
        hold_for = None if link is None else link.body["hold_for"]
        puts, emits = ([], []) if hold_for is None else await status_change(
            ports, scope, hold_for, "discarded")
        deletes = [] if link is None else [Delete("link", target.ref, link.version)]
        await commit(ports.storage, scope, deletes=deletes, puts=puts, emits=[
            _cancelled(target.ref, event.title, event.source_id, target.label), *emits])
        snapshot = Snapshot("external", {
            "title": event.title, "start": iso(event.start), "end": iso(event.end),
            "all_day": event.all_day, "hold_for": hold_for,
            "matter_id": None if link is None else link.body["matter_id"]},
            target.label.trust)
        return target.ref, event.title, snapshot


def _old_values(old: EventRecord, changes: dict[str, Any]) -> dict[str, Any]:
    """撤回修改时交给 ``agenda.update_event`` 的旧值。"""
    out: dict[str, Any] = {"event_id": old.id}
    for name in changes:
        value = getattr(old, name)
        if isinstance(value, datetime):
            value = iso(value)
        elif name == "attendees":
            value = ", ".join(value)
        out[name] = value
    return out


async def restore_event(ports: AgendaPorts, scope: Scope, item_id: str, snapshot: Snapshot,
                        label: Label) -> Restored:
    """恢复删掉的日程：本地的放回原 id，外部的按正本规则重建；占位日程把草稿改回 drafted。"""
    if snapshot.origin == "local":
        record = await resettle(ports, scope, EventRecord.from_body(item_id, snapshot.body))
        puts, _ = ([], []) if record.hold_for is None else await status_change(
            ports, scope, record.hold_for, "drafted")
        await put_back(ports, scope, "event", item_id, record.to_body(), label,
                       [restored_emit("event", item_id, label)], extra_puts=puts)
        view = event_view_of(record, ref=item_id, source_id=None, label=label)
        return Restored(item_id, view.as_json(), "agenda.delete_event", {"event_id": item_id})
    body = snapshot.body
    record = EventRecord(
        id=new_id("ev"), title=check_title(str(body["title"])), description="",
        start=datetime.fromisoformat(body["start"]), end=datetime.fromisoformat(body["end"]),
        timezone=None, all_day=bool(body["all_day"]), matter_id=body.get("matter_id"),
        hold_for=body.get("hold_for"), attendees=(), source="owner", sync="local",
        target_source=None, attempts=0, last_error_code=None)
    hold_for = record.hold_for
    placed = await create_or_park(ports, scope, record=record, label=label,
                                  emits=lambda ref, _sid: [restored_emit("event", ref, label)])
    if hold_for is not None:
        # 草稿改回 drafted，并指向重建后的新外部引用
        puts, _ = await status_change(ports, scope, hold_for, "drafted",
                                      hold_event_ref=placed.ref)
        await commit(ports.storage, scope, puts=puts)
    view = event_view_of(record, ref=placed.ref, source_id=placed.source_id, label=label)
    return Restored(placed.ref, view.as_json(), "agenda.delete_event", {"event_id": placed.ref})


def specs(ports: PortsFn) -> list[CommandSpec]:
    """日程栏的三条命令。"""
    c = EventCommands(ports)
    common: dict[str, Any] = {"section": "calendar", "list_query": "agenda.list_events"}
    return [
        make_spec("agenda.create_event", CreateEvent, c.create, title=("新建日程", "New event"),
                  change="create", **common),
        make_spec("agenda.update_event", UpdateEvent, c.update, title=("修改日程", "Edit event"),
                  change="modify", **common),
        make_spec("agenda.delete_event", EventRef, c.delete, title=("删除日程", "Delete event"),
                  change="delete", **common),
    ]


__all__ = ["HOLD_PREFIX", "CreateEvent", "EventCommands", "EventRef", "UpdateEvent",
           "restore_event", "specs"]
