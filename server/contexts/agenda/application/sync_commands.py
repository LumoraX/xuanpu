"""``agenda.retry_sync``：把一条没写进正本的待办或日程再写一次（手动，或到点的重试经它过闸）。

它是在正本那边新建（``change="create"``）：外来内容引出、标为 ``external`` 的那条也能重试。
撤回时调对应的删（删掉正本那边刚写进去的那条）。闸门拦下（建或补写）时交回不办
（``refused="gate_denied"``），不再自动重试。
"""

from __future__ import annotations

from typing import TYPE_CHECKING

from pydantic import Field

from server.contexts.agenda.application.commanding import (
    Input,
    as_input,
    make_spec,
    refused,
    text,
    with_undo,
)
from server.contexts.agenda.application.sources import WriteFailure
from server.contexts.agenda.application.store import kind_of
from server.contexts.agenda.application.sync import push
from server.contexts.agenda.domain.errors import AgendaRuleError

if TYPE_CHECKING:
    from pydantic import BaseModel

    from server.contexts.agenda.application.ports import PortsFn
    from server.kernel.commands import CommandContext, CommandResult, CommandSpec
    from server.kernel.scope import Scope


class RetrySync(Input):
    """``agenda.retry_sync`` 的入参。"""

    item_id: str = Field(min_length=1, max_length=300, json_schema_extra=text(
        "没写进去的待办或日程（td_ 或 ev_ 开头）", "Unsynced todo or event (td_… or ev_…)"))


def spec(ports: PortsFn) -> CommandSpec:
    """登记 ``agenda.retry_sync``（待办栏）。"""

    async def handle(scope: Scope, model: BaseModel, ctx: CommandContext) -> CommandResult:
        """再写一次正本；写进去交回撤回句柄（撤回就删掉正本那边这条）。"""
        item_id = as_input(RetrySync, model).item_id
        try:
            kind = kind_of(item_id)
        except ValueError as exc:
            raise AgendaRuleError(f"{item_id} 不是待办或日程") from exc
        if kind not in ("todo", "event"):
            raise AgendaRuleError(f"{item_id} 不是待办或日程")
        written = await push(ports(), scope, kind, item_id)
        if isinstance(written, WriteFailure) and written.code == "gate_denied":
            return refused(f"写进 {written.source_id} 被闸门拦下了，先留在玄圃这边，不再自动重试",
                           refused="gate_denied", source_id=written.source_id)
        if isinstance(written, WriteFailure):
            return refused(f"{written.source_id} 那边还是写不进去，稍后会自动再试",
                           refused="unwritable", source_id=written.source_id)
        inverse, key = ("agenda.delete_todo", "todo_id") if kind == "todo" \
            else ("agenda.delete_event", "event_id")
        return await with_undo(ports(), scope, data={"id": written, "local_id": item_id},
                               inverse=inverse, payload={key: written},
                               summary="写进正本")

    return make_spec("agenda.retry_sync", RetrySync, handle, section="todos",
                     title=("再写一次正本", "Retry sync"), change="create",
                     list_query="agenda.sync_status")


__all__ = ["RetrySync", "spec"]
