"""承诺（「更多」的事项栏）：记下、修改、关闭、删除，以及到点（设计稿 5.6）。

这里的承诺只是记下主人说过的约定（主人答应别人的、别人答应主人的），不替主人答应任何人。
到点：主人答应别人的在到期前 24 小时与到期时各一次，别人答应主人的在到期时一次；到点只发
``agenda.CommitmentDue``，提醒主人还是跟进由管家定。关闭、删除时取消定时器。
"""

from __future__ import annotations

import logging
from dataclasses import replace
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
    text,
    with_undo,
)
from server.contexts.agenda.application.restore import (
    Restored,
    Snapshot,
    put_back,
    restored_emit,
)
from server.contexts.agenda.application.store import AgendaStore, Delete, Emit, Put, commit
from server.contexts.agenda.application.views import record_json
from server.contexts.agenda.domain.errors import AgendaRuleError
from server.contexts.agenda.domain.records import CommitmentRecord, check_title, new_id
from server.contexts.agenda.domain.timing import commitment_marks
from server.contexts.agenda.events import (
    CommitmentClosed,
    CommitmentDeleted,
    CommitmentDue,
    CommitmentRecorded,
    CommitmentUpdated,
)
from server.kernel.errors import NotFoundError

if TYPE_CHECKING:
    from collections.abc import Mapping

    from pydantic import BaseModel

    from server.contexts.agenda.application.ports import AgendaPorts, PortsFn
    from server.kernel.commands import CommandContext, CommandResult, CommandSpec
    from server.kernel.scope import Label, OwnerId, Scope
    from server.kernel.storage.ports import Document

logger = logging.getLogger(__name__)

COMMITMENT_TOPIC = "agenda.commitment"
"""承诺定时器的 topic。"""

PHASES = ("before", "due")
Direction = Literal["owner_promised", "promised_to_owner"]
_FIELDS = {"title": "what", "counterparty": "counterpart", "due_at": "due_at",
           "direction": "direction", "matter_id": "matter_id"}
"""入参字段 → 记录字段。"""


def commitment_key(commitment_id: str, phase: str) -> str:
    """承诺定时器的 key。"""
    return f"{COMMITMENT_TOPIC}:{commitment_id}:{phase}"


class RecordCommitment(Input):
    """``agenda.record_commitment``：``title`` 记成「答应了什么」，``counterparty`` 是对方。"""

    title: Title = Field(min_length=1, max_length=500, json_schema_extra=text(
        "答应了什么", "What was promised"))
    due_at: Time = Field(json_schema_extra=text("到期", "Due at"))
    counterparty: str | None = Field(None, max_length=200,
                                     json_schema_extra=text("对方", "Counterparty"))
    direction: Direction = Field("owner_promised", json_schema_extra=text("谁答应谁", "Direction"))
    counterpart_entity: str | None = Field(None, max_length=200, json_schema_extra=text(
        "对方在记忆里的标识", "Counterparty entity"))
    matter_id: str | None = Field(None, json_schema_extra=text("事项", "Matter",
                                                               ref="agenda.matter"))
    source_message_id: str | None = Field(None, max_length=200, json_schema_extra=text(
        "出自哪条消息", "Source message"))


class UpdateCommitment(Input):
    """``agenda.update_commitment``：给了的字段才改；改了到期或方向就重排。"""

    commitment_id: str = Field(min_length=1, json_schema_extra=text(
        "承诺", "Commitment", ref="agenda.commitment"))
    title: str | None = Field(None, min_length=1, max_length=500, json_schema_extra=text(
        "答应了什么", "What was promised"))
    due_at: OptionalTime = Field(None, json_schema_extra=text("到期", "Due at"))
    counterparty: str | None = Field(None, max_length=200,
                                     json_schema_extra=text("对方", "Counterparty"))
    direction: Direction | None = Field(None, json_schema_extra=text("谁答应谁", "Direction"))
    matter_id: str | None = Field(None, json_schema_extra=text("事项", "Matter",
                                                               ref="agenda.matter"))


class CloseCommitment(Input):
    """``agenda.close_commitment``：做到了（kept）或不做了（dropped）。"""

    commitment_id: str = Field(min_length=1, json_schema_extra=text(
        "承诺", "Commitment", ref="agenda.commitment"))
    outcome: Literal["kept", "dropped"] = Field(json_schema_extra=text("结果", "Outcome"))


class CommitmentRef(Input):
    """只指一条承诺的入参。"""

    commitment_id: str = Field(min_length=1, json_schema_extra=text(
        "承诺", "Commitment", ref="agenda.commitment"))


async def arm(ports: AgendaPorts, scope: Scope, record: CommitmentRecord) -> None:
    """按方向排到点（先取消旧的两只，再排该排的）。"""
    await disarm(ports, scope, record.id)
    for phase, moment in commitment_marks(record.direction, record.due_at, ports.clock()):
        await ports.scheduler.schedule(
            scope, key=commitment_key(record.id, phase), at=moment, topic=COMMITMENT_TOPIC,
            payload={"commitment_id": record.id, "phase": phase})


async def disarm(ports: AgendaPorts, scope: Scope, commitment_id: str) -> None:
    """取消这条承诺的两只定时器（没有就算了）。"""
    for phase in PHASES:
        await ports.scheduler.cancel(scope, key=commitment_key(commitment_id, phase))


def _payload(model: type[CommitmentRecorded] | type[CommitmentUpdated],
             record: CommitmentRecord) -> CommitmentRecorded | CommitmentUpdated:
    """记下或修改的事件 payload。"""
    return model(commitment_id=record.id, direction=record.direction,
                 due_at=iso(record.due_at) or "", matter_id=record.matter_id)


def _snapshot_undo(record: CommitmentRecord, doc: Document) -> dict[str, Any]:
    """撤回关闭或删除：用快照恢复。"""
    return {"kind": "commitment", "item_id": record.id,
            "snapshot": Snapshot("local", dict(doc.body), doc.label.trust).to_text()}


class CommitmentCommands:
    """承诺的命令处理函数。"""

    def __init__(self, ports: PortsFn) -> None:
        """注入端口工厂。"""
        self._ports = ports

    async def _get(self, scope: Scope, commitment_id: str) -> Document:
        """取一条承诺；没有抛 ``NotFoundError``。"""
        doc = await AgendaStore(self._ports().storage).get(scope, "commitment", commitment_id)
        if doc is None:
            raise NotFoundError(f"承诺 {commitment_id} 不存在")
        return doc

    async def record(self, scope: Scope, model: BaseModel,
                     ctx: CommandContext) -> CommandResult:
        """记下一条承诺并排到点；撤回时删掉。"""
        x = as_input(RecordCommitment, model)
        ports, label = self._ports(), label_for(ctx)
        record = CommitmentRecord(
            id=new_id("cm"), direction=x.direction, counterpart=x.counterparty or "",
            counterpart_entity=x.counterpart_entity, what=x.title, due_at=x.due_at,
            status="open", matter_id=x.matter_id, source_message_id=x.source_message_id)
        await arm(ports, scope, record)
        await commit(ports.storage, scope,
                     puts=[Put("commitment", record.id, record.to_body(), label, None)],
                     emits=[Emit("agenda.CommitmentRecorded",
                                 _payload(CommitmentRecorded, record), label)])
        return await with_undo(ports, scope, data={"id": record.id, "item": record_json(record)},
                               inverse="agenda.delete_commitment",
                               payload={"commitment_id": record.id}, summary="记下一条承诺")

    async def update(self, scope: Scope, model: BaseModel,
                     ctx: CommandContext) -> CommandResult:
        """改承诺；改了到期或方向且还开着就重排。撤回时改回旧值。"""
        x = as_input(UpdateCommitment, model)
        ports = self._ports()
        doc = await self._get(scope, x.commitment_id)
        old = CommitmentRecord.from_body(doc.id, doc.body)
        given_ = given(x, skip=frozenset({"commitment_id"}))
        for name in ("title", "due_at", "direction"):
            if name in given_ and given_[name] is None:
                raise AgendaRuleError(f"承诺的 {name} 不能清空")
        if "title" in given_:
            check_title(given_["title"])
        if given_.get("counterparty", "") is None:
            given_["counterparty"] = ""
        new = replace(old, **{_FIELDS[k]: v for k, v in given_.items()})
        await commit(ports.storage, scope,
                     puts=[Put("commitment", new.id, new.to_body(), doc.label, doc.version)],
                     emits=[Emit("agenda.CommitmentUpdated",
                                 _payload(CommitmentUpdated, new), doc.label)])
        if new.status == "open" and {"due_at", "direction"} & given_.keys():
            # 提交之后再重排：提交失败时定时器仍与文档一致
            await arm(ports, scope, new)
        inverse: dict[str, Any] = {"commitment_id": old.id}
        for name in given_:
            value = getattr(old, _FIELDS[name])
            inverse[name] = iso(value) if name == "due_at" else value
        return await with_undo(ports, scope, data={"id": new.id, "item": record_json(new)},
                               inverse="agenda.update_commitment", payload=inverse,
                               summary="修改一条承诺")

    async def close(self, scope: Scope, model: BaseModel,
                    ctx: CommandContext) -> CommandResult:
        """关闭承诺并取消到点；撤回时用快照恢复（还开着的重新排）。"""
        x = as_input(CloseCommitment, model)
        ports = self._ports()
        doc = await self._get(scope, x.commitment_id)
        record = replace(CommitmentRecord.from_body(doc.id, doc.body), status=x.outcome)
        await commit(ports.storage, scope,
                     puts=[Put("commitment", record.id, record.to_body(), doc.label,
                               doc.version)],
                     emits=[Emit("agenda.CommitmentClosed", CommitmentClosed(
                         commitment_id=record.id, status=x.outcome), doc.label)])
        # 先提交再取消定时器：提交失败时定时器还在；多出来的到点会因为已关闭而跳过
        await disarm(ports, scope, record.id)
        return await with_undo(ports, scope, data={"id": record.id, "item": record_json(record)},
                               inverse="agenda.restore_item", payload=_snapshot_undo(record, doc),
                               summary="关闭一条承诺")

    async def delete(self, scope: Scope, model: BaseModel,
                     ctx: CommandContext) -> CommandResult:
        """真删并取消到点；撤回时用快照恢复。"""
        ports = self._ports()
        doc = await self._get(scope, as_input(CommitmentRef, model).commitment_id)
        record = CommitmentRecord.from_body(doc.id, doc.body)
        await commit(ports.storage, scope, deletes=[Delete("commitment", doc.id, doc.version)],
                     emits=[Emit("agenda.CommitmentDeleted",
                                 CommitmentDeleted(commitment_id=doc.id), doc.label)])
        await disarm(ports, scope, record.id)
        return await with_undo(ports, scope, data={"id": doc.id}, inverse="agenda.restore_item",
                               payload=_snapshot_undo(record, doc), summary="删除一条承诺")


async def restore_commitment(ports: AgendaPorts, scope: Scope, item_id: str,
                             snapshot: Snapshot, label: Label) -> Restored:
    """恢复一条承诺：放回原样，还开着的重新排到点。"""
    record = CommitmentRecord.from_body(item_id, snapshot.body)
    if record.status == "open":
        await arm(ports, scope, record)
    await put_back(ports, scope, "commitment", item_id, record.to_body(), label,
                   [restored_emit("commitment", item_id, label)])
    return Restored(item_id, record_json(record), "agenda.delete_commitment",
                    {"commitment_id": item_id})


async def on_commitment_timer(ports: AgendaPorts, owner_id: OwnerId,
                              payload: Mapping[str, Any], late_by_seconds: float) -> None:
    """承诺到点：还开着就发 ``agenda.CommitmentDue``（不通知，管家定怎么说）。"""
    scope = await ports.issuer.system(owner_id, actor_id="agenda.timers")
    doc = await AgendaStore(ports.storage).get(scope, "commitment",
                                               str(payload["commitment_id"]))
    if doc is None or doc.body["status"] != "open":
        logger.info("承诺到点，但 %s 已不在或已关闭，跳过", payload["commitment_id"])
        return
    record = CommitmentRecord.from_body(doc.id, doc.body)
    phase: Literal["before", "due"] = "before" if payload["phase"] == "before" else "due"
    await commit(ports.storage, scope, emits=[Emit("agenda.CommitmentDue", CommitmentDue(
        commitment_id=record.id, direction=record.direction,
        due_at=iso(record.due_at) or "", phase=phase), doc.label)])


def specs(ports: PortsFn) -> list[CommandSpec]:
    """承诺的四条命令（事项栏）。"""
    c = CommitmentCommands(ports)
    common: dict[str, Any] = {"section": "matters", "list_query": "agenda.list_commitments"}
    return [
        make_spec("agenda.record_commitment", RecordCommitment, c.record,
                  title=("记下承诺", "Record commitment"), change="create", **common),
        make_spec("agenda.update_commitment", UpdateCommitment, c.update,
                  title=("修改承诺", "Edit commitment"), change="modify", **common),
        make_spec("agenda.close_commitment", CloseCommitment, c.close,
                  title=("关闭承诺", "Close commitment"), change="modify", **common),
        make_spec("agenda.delete_commitment", CommitmentRef, c.delete,
                  title=("删除承诺", "Delete commitment"), change="delete", **common),
    ]


__all__ = ["COMMITMENT_TOPIC", "CloseCommitment", "CommitmentCommands", "CommitmentRef",
           "RecordCommitment", "UpdateCommitment", "on_commitment_timer", "restore_commitment",
           "specs"]
