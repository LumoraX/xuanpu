"""待办的命令（「更多」的待办栏）：新建、修改、完成、重开、删除，以及删除的恢复。

- 新建按正本规则（``sync.create_or_park``）：没连只存本地；连了写进正本、本地只留链接；写不进去先
  存本地并告诉主人。
- 本地待办直接改文档；外部待办先在来源那边找到，只碰只派给主人自己的（别人分来或分给别人的只读），
  写不进去就这次不办，不存本地。
- 每条成功的命令都交回撤回句柄（30 天）：新建 ↔ 删、修改 ↔ 旧值、完成 ↔ 重开、删 ↔ 恢复。
"""

from __future__ import annotations

from dataclasses import dataclass, replace
from datetime import datetime  # noqa: TC003 —— pydantic 运行时解析字段类型
from typing import TYPE_CHECKING, Any

from pydantic import Field

from server.contexts.agenda.application.commanding import (
    Input,
    OptionalTime,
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
from server.contexts.agenda.application.reader import AgendaReader
from server.contexts.agenda.application.restore import (
    Restored,
    Snapshot,
    put_back,
    restored_emit,
)
from server.contexts.agenda.application.sources import WriteFailure, gateway_for
from server.contexts.agenda.application.store import Delete, Emit, Put, commit
from server.contexts.agenda.application.sync import create_or_park, sync_key
from server.contexts.agenda.application.views import (
    todo_from_external,
    todo_view_of,
)
from server.contexts.agenda.domain.errors import AgendaRuleError
from server.contexts.agenda.domain.records import (
    LinkRecord,
    TodoRecord,
    check_description,
    check_title,
    external_ref,
    new_id,
    require_aware,
)
from server.contexts.agenda.domain.timing import retry_delay
from server.contexts.agenda.events import (
    TodoCompleted,
    TodoCreated,
    TodoDeleted,
    TodoReopened,
    TodoUpdated,
    summary_of,
)
from server.kernel.connectors.sources import TodoPatch
from server.kernel.errors import NotFoundError

if TYPE_CHECKING:
    from pydantic import BaseModel

    from server.contexts.agenda.application.ports import AgendaPorts, PortsFn
    from server.kernel.commands import CommandContext, CommandResult, CommandSpec
    from server.kernel.connectors.sources import ExternalTodo
    from server.kernel.scope import Label, Scope
    from server.kernel.storage.ports import Document

_EVENTS = {"agenda.TodoCreated": TodoCreated, "agenda.TodoUpdated": TodoUpdated,
           "agenda.TodoCompleted": TodoCompleted, "agenda.TodoReopened": TodoReopened,
           "agenda.TodoDeleted": TodoDeleted}
_SHARED = "这条待办不只派给你，第一版只读，请在原处改"


class CreateTodo(Input):
    """``agenda.create_todo``：与 ``AgendaApi.create_todo`` 同参。"""

    title: Title = Field(min_length=1, max_length=500, json_schema_extra=text("标题", "Title"))
    description: str = Field("", max_length=20_000,
                             json_schema_extra=text("描述", "Description", multiline=True))
    due: OptionalTime = Field(None, json_schema_extra=text("截止", "Due"))
    matter_id: str | None = Field(None, json_schema_extra=text("事项", "Matter",
                                                               ref="agenda.matter"))
    source: str = Field("owner", max_length=64, json_schema_extra=text("来源", "Source"))


class UpdateTodo(Input):
    """``agenda.update_todo``：给了的字段才改，``None`` 清空截止与事项。"""

    todo_id: str = Field(min_length=1, json_schema_extra=text("待办", "Todo", ref="agenda.todo"))
    title: str | None = Field(None, min_length=1, max_length=500,
                              json_schema_extra=text("标题", "Title"))
    description: str | None = Field(None, max_length=20_000,
                                    json_schema_extra=text("描述", "Description",
                                                           multiline=True))
    due: OptionalTime = Field(None, json_schema_extra=text("截止", "Due"))
    matter_id: str | None = Field(None, json_schema_extra=text("事项", "Matter",
                                                               ref="agenda.matter"))


class TodoRef(Input):
    """只指一条待办的入参（完成、重开、删除）。"""

    todo_id: str = Field(min_length=1, json_schema_extra=text("待办", "Todo", ref="agenda.todo"))


@dataclass(frozen=True)
class _Local:
    """本地的一条待办。"""

    doc: Document
    record: TodoRecord


@dataclass(frozen=True)
class _Remote:
    """正本那边的一条待办（与本地的链接，若有）。"""

    ref: str
    todo: ExternalTodo
    link: Document | None


def _emit(type_: str, ref: str, title: str, due: datetime | None, source_id: str | None,
          label: Label) -> Emit:
    """待办事件：只放引用、标题摘要、截止与来源。"""
    payload = _EVENTS[type_](todo_id=ref, title=summary_of(title), due_at=iso(due),
                             source_id=source_id)
    return Emit(type_, payload, label)


def _remote_label(remote: _Remote) -> Label:
    """外部待办的标签：玄圃建的取链接上的，否则取读来的（外部内容）。"""
    return remote.link.label if remote.link is not None else remote.todo.label


def _api_changes(changes: dict[str, Any]) -> dict[str, Any]:
    """入参字段名（``due``）换成记录字段名（``due_at``），并校验。"""
    if "title" in changes:
        if changes["title"] is None:
            raise AgendaRuleError("标题不能清空")
        check_title(changes["title"])
    if changes.get("description") is not None:
        check_description(changes["description"])
    if changes.get("description", "") is None:
        changes["description"] = ""
    if "due" in changes:
        require_aware(changes["due"])
        changes["due_at"] = changes.pop("due")
    return changes


class TodoCommands:
    """待办栏的命令处理函数。"""

    def __init__(self, ports: PortsFn) -> None:
        """注入端口工厂（用时才取）。"""
        self._ports = ports

    async def _target(self, scope: Scope, ref: str) -> _Local | _Remote:
        """认出一条待办：本地文档，或正本那边的条目。"""
        ports = self._ports()
        found = await AgendaReader(self._ports).resolve(scope, "todo", ref)
        if found.local is not None:
            return _Local(found.local, TodoRecord.from_body(found.local.id, found.local.body))
        if found.source_id is None or found.external_id is None:
            raise NotFoundError(f"待办 {ref} 不存在")
        todo = await gateway_for(ports).find_todo(scope, found.source_id, found.external_id)
        return _Remote(external_ref(found.source_id, found.external_id), todo, found.link)

    # ---- 新建 ----

    async def create(self, scope: Scope, model: BaseModel,
                     ctx: CommandContext) -> CommandResult:
        """新建一条待办（按正本规则）。"""
        x = as_input(CreateTodo, model)
        ports, label = self._ports(), label_for(ctx)
        record = TodoRecord(id=new_id("td"), title=x.title, description=x.description,
                            status="open", due_at=x.due, matter_id=x.matter_id, source=x.source,
                            sync="local", target_source=None, attempts=0, last_error_code=None)
        placed = await create_or_park(ports, scope, record=record, label=label, emits=lambda ref,
                                      sid: [_emit("agenda.TodoCreated", ref, x.title, x.due, sid,
                                                  label)])
        record = replace(record, sync="pending_push" if placed.failure else "local",
                         target_source=placed.failure.source_id if placed.failure else None)
        view = todo_view_of(record, ref=placed.ref, source_id=placed.source_id,
                            trust=label.trust)
        return await with_undo(ports, scope, data={"id": placed.ref, "item": view.as_json()},
                               inverse="agenda.delete_todo", payload={"todo_id": placed.ref},
                               summary=f"新建待办「{summary_of(x.title)}」")

    # ---- 修改 ----

    async def update(self, scope: Scope, model: BaseModel,
                     ctx: CommandContext) -> CommandResult:
        """改给了的字段；撤回时改回旧值。"""
        x = as_input(UpdateTodo, model)
        changes = _api_changes(given(x, skip=frozenset({"todo_id"})))
        target = await self._target(scope, x.todo_id)
        if isinstance(target, _Local):
            return await self._update_local(scope, target, changes)
        return await self._update_remote(scope, target, changes, label_for(ctx))

    async def _update_local(self, scope: Scope, target: _Local,
                            changes: dict[str, Any]) -> CommandResult:
        """改本地待办的文档。"""
        ports, old = self._ports(), target.record
        new = replace(old, **changes)
        await commit(ports.storage, scope,
                     puts=[Put("todo", old.id, new.to_body(), target.doc.label,
                               target.doc.version)],
                     emits=[_emit("agenda.TodoUpdated", old.id, new.title, new.due_at, None,
                                  target.doc.label)])
        inverse = {"todo_id": old.id, **{
            ("due" if k == "due_at" else k): (iso(getattr(old, k)) if k == "due_at"
                                              else getattr(old, k)) for k in changes}}
        view = todo_view_of(new, ref=old.id, source_id=None, trust=target.doc.label.trust)
        return await with_undo(ports, scope, data={"id": old.id, "item": view.as_json()},
                               inverse="agenda.update_todo", payload=inverse,
                               summary=f"修改待办「{summary_of(new.title)}」")

    async def _update_remote(self, scope: Scope, target: _Remote, changes: dict[str, Any],
                             label: Label) -> CommandResult:
        """改正本那边的待办：标题、截止写进来源，事项归属记在本地链接上。"""
        if not target.todo.assigned_to_owner_only:
            return refused(_SHARED, refused="others")
        if "description" in changes:
            raise AgendaRuleError("外部待办没有描述可改")
        if "due_at" in changes and changes["due_at"] is None:
            raise AgendaRuleError("外部待办的截止时间第一版清不掉，请在原处改")
        ports, old = self._ports(), target.todo
        todo = old
        if "title" in changes or "due_at" in changes:
            patch = TodoPatch(title=changes.get("title"), due=changes.get("due_at"))
            gateway = gateway_for(ports)
            written = await gateway.write(old.source_id, lambda: gateway.todos(
                old.source_id).update_todo(scope, old.external_id, patch))
            if isinstance(written, WriteFailure):
                return unwritable(old.source_id)
            todo = written
        link = await self._relink(scope, target, changes, label)
        inverse: dict[str, Any] = {"todo_id": target.ref}
        if "title" in changes:
            inverse["title"] = old.title
        if "due_at" in changes and old.due is not None:
            # 外部待办的截止清不掉：原来没有截止的，撤回时只改回其余字段
            inverse["due"] = iso(old.due)
        if "matter_id" in changes:
            inverse["matter_id"] = None if target.link is None \
                else target.link.body["matter_id"]
        view = todo_from_external(todo, link)
        return await with_undo(ports, scope, data={"id": target.ref, "item": view.as_json()},
                               inverse="agenda.update_todo", payload=inverse,
                               summary=f"修改待办「{summary_of(todo.title)}」")

    async def _relink(self, scope: Scope, target: _Remote, changes: dict[str, Any],
                      label: Label) -> Document | None:
        """外部待办的事项归属记在链接上（没有链接就建一条）；同一事务发 ``TodoUpdated``。"""
        ports, todo = self._ports(), target.todo
        emit = _emit("agenda.TodoUpdated", target.ref, changes.get("title", todo.title),
                     changes.get("due_at", todo.due), todo.source_id, _remote_label(target))
        if "matter_id" not in changes:
            await commit(ports.storage, scope, emits=[emit])
            return target.link
        if target.link is not None:
            link = LinkRecord.from_body(target.link.id, target.link.body)
            link_label, version = target.link.label, target.link.version
        else:
            link = LinkRecord(id=target.ref, kind="todo", source_id=todo.source_id,
                              external_id=todo.external_id, matter_id=None, hold_for=None,
                              local_id=None)
            link_label, version = label, None
        link = replace(link, matter_id=changes["matter_id"])
        await commit(ports.storage, scope,
                     puts=[Put("link", link.id, link.to_body(), link_label, version)],
                     emits=[emit])
        return await ports.storage.documents.get(scope, "agenda.link", link.id)

    # ---- 完成与重开 ----

    async def complete(self, scope: Scope, model: BaseModel,
                       ctx: CommandContext) -> CommandResult:
        """标为完成；撤回时重开。"""
        return await self._set_done(scope, as_input(TodoRef, model).todo_id, done=True)

    async def reopen(self, scope: Scope, model: BaseModel,
                     ctx: CommandContext) -> CommandResult:
        """重新打开；撤回时再标完成。"""
        return await self._set_done(scope, as_input(TodoRef, model).todo_id, done=False)

    async def _set_done(self, scope: Scope, ref: str, *, done: bool) -> CommandResult:
        """改完成状态：本地改文档，外部调来源。"""
        ports = self._ports()
        target = await self._target(scope, ref)
        event = "agenda.TodoCompleted" if done else "agenda.TodoReopened"
        if isinstance(target, _Local):
            new = replace(target.record, status="done" if done else "open")
            await commit(ports.storage, scope,
                         puts=[Put("todo", new.id, new.to_body(), target.doc.label,
                                   target.doc.version)],
                         emits=[_emit(event, new.id, new.title, new.due_at, None,
                                      target.doc.label)])
            item_ref = new.id
            item = todo_view_of(new, ref=new.id, source_id=None,
                                trust=target.doc.label.trust).as_json()
        else:
            if not target.todo.assigned_to_owner_only:
                return refused(_SHARED, refused="others")
            written = await self._write_done(scope, target.todo, done)
            if isinstance(written, WriteFailure):
                return unwritable(target.todo.source_id)
            await commit(ports.storage, scope, emits=[_emit(
                event, target.ref, written.title, written.due, written.source_id,
                _remote_label(target))])
            item_ref, item = target.ref, todo_from_external(written, target.link).as_json()
        return await with_undo(
            ports, scope, data={"id": item_ref, "item": item},
            inverse="agenda.reopen_todo" if done else "agenda.complete_todo",
            payload={"todo_id": item_ref}, summary=("完成" if done else "重开") + "待办")

    async def _write_done(self, scope: Scope, todo: ExternalTodo,
                          done: bool) -> ExternalTodo | WriteFailure:
        """在来源那边标完成或重开。"""
        gateway = gateway_for(self._ports())
        source = gateway.todos(todo.source_id)
        if done:
            return await gateway.write(todo.source_id,
                                       lambda: source.complete_todo(scope, todo.external_id))
        return await gateway.write(todo.source_id, lambda: source.update_todo(
            scope, todo.external_id, TodoPatch(done=False)))

    # ---- 删除与恢复 ----

    async def delete(self, scope: Scope, model: BaseModel,
                     ctx: CommandContext) -> CommandResult:
        """真删；撤回时用快照恢复。"""
        ports = self._ports()
        target = await self._target(scope, as_input(TodoRef, model).todo_id)
        if isinstance(target, _Local):
            record, doc = target.record, target.doc
            await commit(ports.storage, scope, deletes=[Delete("todo", record.id, doc.version)],
                         emits=[_emit("agenda.TodoDeleted", record.id, record.title,
                                      record.due_at, None, doc.label)])
            if record.sync == "pending_push":
                await ports.scheduler.cancel(scope, key=sync_key(record.id))
            ref, title = record.id, record.title
            snapshot = Snapshot("local", dict(doc.body), doc.label.trust)
        else:
            if not target.todo.assigned_to_owner_only:
                return refused(_SHARED, refused="others")
            failed = await self._delete_remote(scope, target)
            if failed is not None:
                return failed
            ref, title = target.ref, target.todo.title
            snapshot = Snapshot("external", {
                "title": title, "due_at": iso(target.todo.due),
                "matter_id": None if target.link is None else target.link.body["matter_id"]},
                _remote_label(target).trust)
        return await with_undo(ports, scope, data={"id": ref}, inverse="agenda.restore_item",
                               payload={"kind": "todo", "item_id": ref,
                                        "snapshot": snapshot.to_text()},
                               summary=f"删除待办「{summary_of(title)}」")

    async def _delete_remote(self, scope: Scope, target: _Remote) -> CommandResult | None:
        """在来源那边删，并删掉本地链接；写不进去交回拒绝的结果。"""
        ports, todo = self._ports(), target.todo
        gateway = gateway_for(ports)
        written = await gateway.write(todo.source_id, lambda: gateway.todos(
            todo.source_id).delete_todo(scope, todo.external_id))
        if isinstance(written, WriteFailure):
            return unwritable(todo.source_id)
        deletes = [] if target.link is None else [Delete("link", target.ref,
                                                         target.link.version)]
        await commit(ports.storage, scope, deletes=deletes, emits=[_emit(
            "agenda.TodoDeleted", target.ref, todo.title, todo.due, todo.source_id,
            _remote_label(target))])
        return None


async def restore_todo(ports: AgendaPorts, scope: Scope, item_id: str, snapshot: Snapshot,
                       label: Label) -> Restored:
    """恢复一条删掉的待办：本地的放回原 id（在等写进正本的接着排重试），外部的按正本规则重建。"""
    if snapshot.origin == "local":
        record = TodoRecord.from_body(item_id, snapshot.body)
        if record.sync == "pending_push":
            await ports.scheduler.schedule(
                scope, key=sync_key(item_id), at=ports.clock() + retry_delay(
                    max(1, record.attempts)), topic="agenda.sync",
                payload={"kind": "todo", "id": item_id})
        await put_back(ports, scope, "todo", item_id, record.to_body(), label,
                       [restored_emit("todo", item_id, label)])
        view = todo_view_of(record, ref=item_id, source_id=None, trust=label.trust)
        return Restored(item_id, view.as_json(), "agenda.delete_todo", {"todo_id": item_id})
    body = snapshot.body
    due = None if body.get("due_at") is None else datetime.fromisoformat(body["due_at"])
    record = TodoRecord(id=new_id("td"), title=check_title(str(body["title"])), description="",
                        status="open", due_at=due, matter_id=body.get("matter_id"),
                        source="owner", sync="local", target_source=None, attempts=0,
                        last_error_code=None)
    placed = await create_or_park(ports, scope, record=record, label=label,
                                  emits=lambda ref, _sid: [restored_emit("todo", ref, label)])
    view = todo_view_of(record, ref=placed.ref, source_id=placed.source_id, trust=label.trust)
    return Restored(placed.ref, view.as_json(), "agenda.delete_todo", {"todo_id": placed.ref})


def specs(ports: PortsFn) -> list[CommandSpec]:
    """待办栏的五条命令。"""
    c = TodoCommands(ports)
    common: dict[str, Any] = {"section": "todos", "list_query": "agenda.list_todos"}
    return [
        make_spec("agenda.create_todo", CreateTodo, c.create, title=("新建待办", "New todo"),
                  change="create", **common),
        make_spec("agenda.update_todo", UpdateTodo, c.update, title=("修改待办", "Edit todo"),
                  change="modify", **common),
        make_spec("agenda.complete_todo", TodoRef, c.complete,
                  title=("完成待办", "Complete todo"), change="modify", **common),
        make_spec("agenda.reopen_todo", TodoRef, c.reopen, title=("重开待办", "Reopen todo"),
                  change="modify", **common),
        make_spec("agenda.delete_todo", TodoRef, c.delete, title=("删除待办", "Delete todo"),
                  change="delete", **common),
    ]


__all__ = ["CreateTodo", "TodoCommands", "TodoRef", "UpdateTodo", "restore_todo", "specs"]
