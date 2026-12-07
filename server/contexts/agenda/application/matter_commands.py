"""事项（「更多」的事项栏）：新建、修改、归档。事项把待办、日程、提醒、承诺归到一起。"""

from __future__ import annotations

from dataclasses import replace
from typing import TYPE_CHECKING, Any, Literal

from pydantic import Field

from server.contexts.agenda.application.commanding import (
    Input,
    Title,
    as_input,
    given,
    label_for,
    make_spec,
    text,
    with_undo,
)
from server.contexts.agenda.application.restore import Restored, Snapshot, put_back, restored_emit
from server.contexts.agenda.application.store import AgendaStore, Delete, Emit, Put, commit
from server.contexts.agenda.application.views import record_json
from server.contexts.agenda.domain.errors import AgendaRuleError
from server.contexts.agenda.domain.records import (
    MatterRecord,
    check_description,
    check_title,
    new_id,
)
from server.contexts.agenda.events import MatterChanged, summary_of
from server.kernel.errors import NotFoundError

if TYPE_CHECKING:
    from pydantic import BaseModel

    from server.contexts.agenda.application.ports import AgendaPorts, PortsFn
    from server.kernel.commands import CommandContext, CommandResult, CommandSpec
    from server.kernel.scope import Label, Scope

Status = Literal["active", "completed", "archived"]
ChangeKind = Literal["created", "updated", "archived", "restored", "deleted"]


class CreateMatter(Input):
    """``agenda.create_matter`` 的入参。"""

    title: Title = Field(min_length=1, max_length=500, json_schema_extra=text("标题", "Title"))
    description: str = Field("", max_length=20_000,
                             json_schema_extra=text("描述", "Description", multiline=True))


class UpdateMatter(Input):
    """``agenda.update_matter``：给了的字段才改。"""

    matter_id: str = Field(min_length=1, json_schema_extra=text("事项", "Matter",
                                                               ref="agenda.matter"))
    title: str | None = Field(None, min_length=1, max_length=500,
                              json_schema_extra=text("标题", "Title"))
    description: str | None = Field(None, max_length=20_000, json_schema_extra=text(
        "描述", "Description", multiline=True))
    status: Status | None = Field(None, json_schema_extra=text("状态", "Status"))


class MatterRef(Input):
    """只指一件事项的入参。"""

    matter_id: str = Field(min_length=1, json_schema_extra=text("事项", "Matter",
                                                               ref="agenda.matter"))


def _emit(record: MatterRecord, change: ChangeKind, label: Label) -> Emit:
    """``agenda.MatterChanged``。"""
    return Emit("agenda.MatterChanged", MatterChanged(
        matter_id=record.id, title=summary_of(record.title), status=record.status,
        change=change), label)


class MatterCommands:
    """事项栏（事项部分）的命令处理函数。"""

    def __init__(self, ports: PortsFn) -> None:
        """注入端口工厂。"""
        self._ports = ports

    async def create(self, scope: Scope, model: BaseModel,
                     ctx: CommandContext) -> CommandResult:
        """新建事项；撤回时归档。"""
        x = as_input(CreateMatter, model)
        ports, label = self._ports(), label_for(ctx)
        record = MatterRecord(id=new_id("mt"), title=x.title,
                              description=check_description(x.description), status="active")
        await commit(ports.storage, scope, puts=[Put("matter", record.id, record.to_body(),
                                                     label, None)],
                     emits=[_emit(record, "created", label)])
        return await with_undo(ports, scope, data={"id": record.id, "item": record_json(record)},
                               inverse="agenda.archive_matter", payload={"matter_id": record.id},
                               summary=f"新建事项「{summary_of(x.title)}」")

    async def update(self, scope: Scope, model: BaseModel,
                     ctx: CommandContext) -> CommandResult:
        """改事项；撤回时改回旧值。"""
        x = as_input(UpdateMatter, model)
        changes = given(x, skip=frozenset({"matter_id"}))
        for name in ("title", "status"):
            if name in changes and changes[name] is None:
                raise AgendaRuleError(f"事项的 {name} 不能清空")
        if "title" in changes:
            check_title(changes["title"])
        if "description" in changes:
            changes["description"] = check_description(changes["description"] or "")
        return await self._change(scope, x.matter_id, changes)

    async def archive(self, scope: Scope, model: BaseModel,
                      ctx: CommandContext) -> CommandResult:
        """归档；撤回时回到原来的状态。"""
        return await self._change(scope, as_input(MatterRef, model).matter_id,
                                  {"status": "archived"})

    async def delete(self, scope: Scope, model: BaseModel,
                     ctx: CommandContext) -> CommandResult:
        """删除事项（真删，30 天内可经撤回快照恢复）。"""
        matter_id = as_input(MatterRef, model).matter_id
        ports = self._ports()
        doc = await AgendaStore(ports.storage).get(scope, "matter", matter_id)
        if doc is None:
            raise NotFoundError(f"事项 {matter_id} 不存在")
        record = MatterRecord.from_body(doc.id, doc.body)
        await commit(ports.storage, scope,
                     deletes=[Delete("matter", record.id, doc.version)],
                     emits=[_emit(record, "deleted", doc.label)])
        snapshot = Snapshot("local", dict(doc.body), doc.label.trust)
        return await with_undo(
            ports, scope, data={"id": record.id, "deleted": True},
            inverse="agenda.restore_item",
            payload={"kind": "matter", "item_id": record.id, "snapshot": snapshot.to_text()},
            summary=f"删除事项「{summary_of(record.title)}」")

    async def _change(self, scope: Scope, matter_id: str,
                      changes: dict[str, Any]) -> CommandResult:
        """改一件事项并发 ``MatterChanged``；交回撤回到旧值的句柄。"""
        ports = self._ports()
        doc = await AgendaStore(ports.storage).get(scope, "matter", matter_id)
        if doc is None:
            raise NotFoundError(f"事项 {matter_id} 不存在")
        old = MatterRecord.from_body(doc.id, doc.body)
        new = replace(old, **changes)
        kind: ChangeKind = "archived" if changes == {"status": "archived"} else "updated"
        await commit(ports.storage, scope,
                     puts=[Put("matter", new.id, new.to_body(), doc.label, doc.version)],
                     emits=[_emit(new, kind, doc.label)])
        inverse = {"matter_id": old.id, **{k: getattr(old, k) for k in changes}}
        return await with_undo(ports, scope, data={"id": new.id, "item": record_json(new)},
                               inverse="agenda.update_matter", payload=inverse,
                               summary=f"修改事项「{summary_of(new.title)}」")


async def restore_matter(ports: AgendaPorts, scope: Scope, item_id: str, snapshot: Snapshot,
                         label: Label) -> Restored:
    """恢复一件事项：放回原样。"""
    record = MatterRecord.from_body(item_id, snapshot.body)
    await put_back(ports, scope, "matter", item_id, record.to_body(), label,
                   [restored_emit("matter", item_id, label), _emit(record, "restored", label)])
    return Restored(item_id, record_json(record), "agenda.delete_matter",
                    {"matter_id": item_id})


def specs(ports: PortsFn) -> list[CommandSpec]:
    """事项的四条命令。"""
    c = MatterCommands(ports)
    common: dict[str, Any] = {"section": "matters", "list_query": "agenda.list_matters"}
    return [
        make_spec("agenda.create_matter", CreateMatter, c.create,
                  title=("新建事项", "New matter"), change="create", **common),
        make_spec("agenda.update_matter", UpdateMatter, c.update,
                  title=("修改事项", "Edit matter"), change="modify", **common),
        make_spec("agenda.archive_matter", MatterRef, c.archive,
                  title=("归档事项", "Archive matter"), change="modify", **common),
        make_spec("agenda.delete_matter", MatterRef, c.delete,
                  title=("删除事项", "Delete matter"), change="delete", **common),
    ]


__all__ = ["CreateMatter", "MatterCommands", "MatterRef", "UpdateMatter", "restore_matter",
           "specs"]
