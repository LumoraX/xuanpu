"""委托的领域命令与查询：手动兜底的收掉与重新打开，成功后登记 30 天撤回。

两条命令互为反向：收掉的撤回是重新打开；重新打开的撤回是带原结局的收掉。
找不到或状态不对（``NotFoundError`` / ``ConflictError``）不抛，交回 ``ok=False`` 与理由。
"""

from __future__ import annotations

from dataclasses import replace
from typing import TYPE_CHECKING, Any

from server.contexts.steward.commission.domain.model import summary_of
from server.contexts.steward.commission.forms import (
    DEFAULT_OUTCOME,
    CloseCommissionInput,
    OpenCommissionsParams,
    ReopenCommissionInput,
)
from server.kernel.commands import CommandContext, CommandResult, CommandSpec, QuerySpec
from server.kernel.errors import ConflictError, NotFoundError
from server.kernel.forms import form_from_model
from server.kernel.gate.ports import EffectClass

if TYPE_CHECKING:
    from collections.abc import Callable

    from pydantic import BaseModel

    from server.contexts.steward.commission.api import Commission
    from server.contexts.steward.commission.application.service import CommissionService
    from server.kernel.gate.ports import UndoRegistry
    from server.kernel.scope import Scope

CLOSE = "steward.close_commission"
REOPEN = "steward.reopen_commission"
OPEN_QUERY = "steward.open_commissions"


def commission_view(c: Commission) -> dict[str, Any]:
    """委托的 JSON 形状：时间是 ISO-8601 字符串，``last_step`` 与 ``blocker`` 是嵌套字典或 None。"""
    step = c.last_step
    blocker = c.blocker
    return {
        "id": c.id,
        "brief": c.brief,
        "state": c.state,
        "source_message_id": c.source_message_id,
        "opened_at": c.opened_at.isoformat(),
        "updated_at": c.updated_at.isoformat(),
        "last_step": None if step is None else {
            "kind": step.kind, "summary": step.summary, "ref": step.ref,
            "expect_by": None if step.expect_by is None else step.expect_by.isoformat()},
        "blocker": None if blocker is None else {
            "reason": blocker.reason, "alternatives": list(blocker.alternatives),
            "needs_from_owner": blocker.needs_from_owner},
        "outcome": c.outcome,
    }


def commission_commands(
    service: Callable[[], CommissionService], undo: Callable[[], UndoRegistry],
) -> tuple[list[CommandSpec], list[QuerySpec]]:
    """委托的命令与查询；服务与撤回登记处用时才取，装配期不必就绪。"""

    async def close(scope: Scope, payload: BaseModel, ctx: CommandContext) -> CommandResult:
        """收掉：成功后登记「重新打开」作撤回。"""
        data = _as(CloseCommissionInput, payload)
        try:
            closed = await service().close(scope, data.commission_id, data.outcome)
        except (NotFoundError, ConflictError) as exc:
            return CommandResult(ok=False, data={}, reason=str(exc))
        handle = await undo().register(
            scope, command=REOPEN, inverse={"commission_id": closed.id},
            summary=f"重新打开委托「{summary_of(closed.brief)}」")
        return CommandResult(ok=True, data=commission_view(closed), undo=handle)

    async def reopen(scope: Scope, payload: BaseModel, ctx: CommandContext) -> CommandResult:
        """重新打开：先读原结局，成功后登记带原结局的「收掉」作撤回。"""
        data = _as(ReopenCommissionInput, payload)
        svc = service()
        try:
            before = await svc.get(scope, data.commission_id)
            if before is None:
                raise NotFoundError(f"没有这件委托 {data.commission_id}")
            reopened = await svc.reopen(scope, data.commission_id)
        except (NotFoundError, ConflictError) as exc:
            return CommandResult(ok=False, data={}, reason=str(exc))
        handle = await undo().register(
            scope, command=CLOSE,
            inverse={"commission_id": reopened.id, "outcome": before.outcome or DEFAULT_OUTCOME},
            summary=f"重新收掉委托「{summary_of(reopened.brief)}」")
        return CommandResult(ok=True, data=commission_view(reopened), undo=handle)

    async def open_commissions(scope: Scope, params: BaseModel) -> Any:
        """还没收口的委托。"""
        return {"items": [commission_view(c) for c in await service().open_commissions(scope)]}

    base = form_from_model(CloseCommissionInput, section="matters")
    close_form = replace(base, list_query=OPEN_QUERY)
    reopen_form = replace(form_from_model(ReopenCommissionInput, section="matters"),
                          list_query=OPEN_QUERY)
    commands = [
        CommandSpec(name=CLOSE, input_model=CloseCommissionInput, handler=close,
                    form=close_form, effect=EffectClass.OWNER_DOMAIN,
                    title={"zh": "收掉这件委托", "en": "Close commission"}, change="modify"),
        CommandSpec(name=REOPEN, input_model=ReopenCommissionInput, handler=reopen,
                    form=reopen_form, effect=EffectClass.OWNER_DOMAIN,
                    title={"zh": "重新打开这件委托", "en": "Reopen commission"},
                    change="modify"),
    ]
    queries = [QuerySpec(name=OPEN_QUERY, params_model=OpenCommissionsParams,
                         handler=open_commissions)]
    return commands, queries


def _as[M: BaseModel](model: type[M], payload: BaseModel) -> M:
    """把校验过的入参收窄成具体模型；类型不对是程序员的错。"""
    if not isinstance(payload, model):
        raise TypeError(f"入参应是 {model.__name__}")
    return payload
