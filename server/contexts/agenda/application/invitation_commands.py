"""邀请草稿（设计稿 5.3「不动别人」）：玄圃只拟、由主人自己发。

要约别人时，管家占好主人的时间（占位日程只有主人自己），把邀请拟好；改、删有别人参与的日程时，
不调来源，拟一份改期草稿。这里是草稿的两条命令（拟、丢弃），以及日程命令共用的拟稿与改状态助手。
"""

from __future__ import annotations

from dataclasses import replace
from typing import TYPE_CHECKING, Any, Literal

from pydantic import Field, field_validator, model_validator

from server.contexts.agenda.application.commanding import (
    Input,
    Time,
    Title,
    as_input,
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
from server.contexts.agenda.domain.participants import others, split_attendees
from server.contexts.agenda.domain.records import InvitationRecord, check_span, new_id
from server.contexts.agenda.events import InvitationDiscarded, InvitationDrafted
from server.kernel.errors import NotFoundError

if TYPE_CHECKING:
    from datetime import datetime

    from pydantic import BaseModel

    from server.contexts.agenda.application.ports import AgendaPorts, PortsFn
    from server.kernel.commands import CommandContext, CommandResult, CommandSpec
    from server.kernel.scope import Label, Scope

Status = Literal["drafted", "sent_by_owner", "discarded"]


def join_attendees(value: Any) -> Any:
    """参与人既收逗号分隔的文字也收列表：列表拼成逗号分隔（表单与管家同一个入参）。"""
    if isinstance(value, list | tuple):
        return ", ".join(str(v) for v in value)
    return value


class DraftInvitation(Input):
    """``agenda.draft_invitation``：拟一份邀请（主人自己发）。"""

    title: Title = Field(min_length=1, max_length=500, json_schema_extra=_t("标题", "Title"))
    attendees: str = Field(min_length=1, max_length=5_000, json_schema_extra=_t(
        "参与人（逗号分隔）", "Attendees (comma separated)"))
    start: Time = Field(json_schema_extra=_t("开始", "Start"))
    end: Time = Field(json_schema_extra=_t("结束", "End"))
    text: str = Field("", max_length=20_000,
                      json_schema_extra=_t("邀请正文", "Message", multiline=True))
    hold_event_ref: str | None = Field(None, json_schema_extra=_t("占位日程", "Hold event",
                                                                    ref="agenda.event"))

    _join = field_validator("attendees", mode="before")(join_attendees)

    @model_validator(mode="after")
    def _span(self) -> DraftInvitation:
        """结束晚于开始。"""
        check_span(self.start, self.end)
        return self


class InvitationRef(Input):
    """只指一份草稿的入参。"""

    invitation_id: str = Field(min_length=1, json_schema_extra=_t(
        "邀请草稿", "Invitation draft", ref="agenda.invitation"))


def draft_writes(*, title: str, attendees: tuple[str, ...], start: datetime, end: datetime,
                 body: str, hold_event_ref: str | None, label: Label,
                 invitation_id: str | None = None) -> tuple[InvitationRecord, Put, Emit]:
    """一份草稿的写入与 ``agenda.InvitationDrafted``（参与人已去掉主人自己），交给调用方提交。"""
    if not attendees:
        raise AgendaRuleError("邀请至少要有一位别人")
    record = InvitationRecord(id=invitation_id or new_id("iv"), title=title,
                              attendees=attendees, start=start, end=end, text=body,
                              hold_event_ref=hold_event_ref, status="drafted")
    drafted = InvitationDrafted(invitation_id=record.id, hold_event_ref=hold_event_ref,
                                start=record.to_body()["start"], end=record.to_body()["end"])
    return (record, Put("invitation", record.id, record.to_body(), label, None),
            Emit("agenda.InvitationDrafted", drafted, label))


async def draft(ports: AgendaPorts, scope: Scope, *, title: str, attendees: tuple[str, ...],
                start: datetime, end: datetime, body: str, hold_event_ref: str | None,
                label: Label) -> InvitationRecord:
    """拟一份草稿并提交。"""
    record, put, emit = draft_writes(title=title, attendees=attendees, start=start, end=end,
                                     body=body, hold_event_ref=hold_event_ref, label=label)
    await commit(ports.storage, scope, puts=[put], emits=[emit])
    return record


async def status_change(ports: AgendaPorts, scope: Scope, invitation_id: str, status: Status,
                        *, hold_event_ref: str | None = None) -> tuple[list[Put], list[Emit]]:
    """把一份草稿改成 ``status`` 的写法（占位日程删掉或恢复时与之同一事务）；草稿不在就不改。

    ``hold_event_ref`` 给了就一并改指向（外部占位日程恢复后是新的外部引用）。
    """
    doc = await AgendaStore(ports.storage).get(scope, "invitation", invitation_id)
    if doc is None or (doc.body["status"] == status and hold_event_ref is None):
        return [], []
    record = replace(InvitationRecord.from_body(doc.id, doc.body), status=status)
    if hold_event_ref is not None:
        record = replace(record, hold_event_ref=hold_event_ref)
    puts = [Put("invitation", record.id, record.to_body(), doc.label, doc.version)]
    if status == "discarded":
        return puts, [Emit("agenda.InvitationDiscarded",
                           InvitationDiscarded(invitation_id=record.id), doc.label)]
    return puts, []


class InvitationCommands:
    """邀请草稿的命令处理函数。"""

    def __init__(self, ports: PortsFn) -> None:
        """注入端口工厂。"""
        self._ports = ports

    async def draft(self, scope: Scope, model: BaseModel, ctx: CommandContext) -> CommandResult:
        """拟一份邀请；撤回时丢弃。"""
        x = as_input(DraftInvitation, model)
        ports = self._ports()
        profile = await ports.profiles.profile(scope)
        people = others(split_attendees(x.attendees), email=profile.email,
                        display_name=profile.display_name)
        record = await draft(ports, scope, title=x.title, attendees=people, start=x.start,
                             end=x.end, body=x.text, hold_event_ref=x.hold_event_ref,
                             label=label_for(ctx))
        return await with_undo(ports, scope, data={"id": record.id, "item": record_json(record)},
                               inverse="agenda.discard_invitation",
                               payload={"invitation_id": record.id}, summary="拟一份邀请")

    async def discard(self, scope: Scope, model: BaseModel,
                      ctx: CommandContext) -> CommandResult:
        """丢弃草稿（标为 discarded）；撤回时恢复原样。"""
        x = as_input(InvitationRef, model)
        ports = self._ports()
        doc = await AgendaStore(ports.storage).get(scope, "invitation", x.invitation_id)
        if doc is None:
            raise NotFoundError(f"邀请草稿 {x.invitation_id} 不存在")
        snapshot = Snapshot("local", dict(doc.body), doc.label.trust)
        puts, emits = await status_change(ports, scope, doc.id, "discarded")
        await commit(ports.storage, scope, puts=puts, emits=emits)
        record = replace(InvitationRecord.from_body(doc.id, doc.body), status="discarded")
        return await with_undo(ports, scope, data={"id": doc.id, "item": record_json(record)},
                               inverse="agenda.restore_item",
                               payload={"kind": "invitation", "item_id": doc.id,
                                        "snapshot": snapshot.to_text()},
                               summary="丢弃邀请草稿")


async def restore_invitation(ports: AgendaPorts, scope: Scope, item_id: str,
                             snapshot: Snapshot, label: Label) -> Restored:
    """恢复一份草稿：放回原样（草稿只在本地）。"""
    record = InvitationRecord.from_body(item_id, snapshot.body)
    await put_back(ports, scope, "invitation", item_id, record.to_body(), label,
                   [restored_emit("invitation", item_id, label)])
    return Restored(item_id, record_json(record), "agenda.discard_invitation",
                    {"invitation_id": item_id})


def specs(ports: PortsFn) -> list[CommandSpec]:
    """邀请草稿的两条命令（日程栏）。"""
    c = InvitationCommands(ports)
    common: dict[str, Any] = {"section": "calendar", "list_query": "agenda.list_invitations"}
    return [
        make_spec("agenda.draft_invitation", DraftInvitation, c.draft,
                  title=("拟邀请", "Draft invitation"), change="create", **common),
        make_spec("agenda.discard_invitation", InvitationRef, c.discard,
                  title=("丢弃邀请草稿", "Discard invitation draft"), change="modify",
                  **common),
    ]


__all__ = ["DraftInvitation", "InvitationCommands", "InvitationRef", "draft", "draft_writes",
           "join_attendees", "restore_invitation", "specs", "status_change"]
