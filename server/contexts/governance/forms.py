"""治理的命令与查询：撤回、对待定事项拍板，以及「更多」记录栏的三份列表。

命令的表单由入参模型导出（红线 8：不靠模型也能在「更多」里撤回、拍板）；查询的结果是可直接转
JSON 的字典，时间一律写成 ISO 字符串。
"""

from __future__ import annotations

from dataclasses import replace
from typing import TYPE_CHECKING

from pydantic import BaseModel, Field

from server.contexts.governance.domain.models import stamp
from server.kernel.commands import CommandResult, CommandSpec, QuerySpec
from server.kernel.forms import form_from_model
from server.kernel.gate.ports import EffectClass

if TYPE_CHECKING:
    from server.contexts.governance.api import PendingDecision
    from server.contexts.governance.application import Provider
    from server.contexts.governance.application.gate_service import GovernedGate
    from server.contexts.governance.application.governance_service import GovernanceService
    from server.contexts.governance.application.undo_service import GovernedUndo
    from server.kernel.commands import CommandContext
    from server.kernel.gate.ports import UndoRegistry
    from server.kernel.scope import Scope

__all__ = ["command_specs", "query_specs"]

SECTION = "records"


class UndoInput(BaseModel):
    """撤回一次改动的入参。"""

    undo_id: str = Field(json_schema_extra={"label": {"zh": "撤回号", "en": "Undo ID"}})


class ResolveInput(BaseModel):
    """对待定事项拍板的入参。"""

    decision_id: str = Field(
        json_schema_extra={"label": {"zh": "待定事项", "en": "Pending item"}})
    approved: bool = Field(
        json_schema_extra={"label": {"zh": "按办成了记", "en": "Count as done"}})


class RecordsParams(BaseModel):
    """留痕翻页的参数。"""

    after: str | None = Field(
        None, json_schema_extra={"label": {"zh": "从哪条之后", "en": "After"}})
    limit: int = Field(50, ge=1, le=200,
                       json_schema_extra={"label": {"zh": "条数", "en": "Limit"}})


class NoParams(BaseModel):
    """不带参数的查询。"""


def command_specs(*, gate: Provider[GovernedGate],
                  undo: Provider[UndoRegistry]) -> list[CommandSpec]:
    """治理的两条命令；闸门与撤回登记处延迟取（组合时还没装好）。"""

    async def run_undo(scope: Scope, payload: BaseModel, ctx: CommandContext) -> CommandResult:
        """撤回：交回撤回登记处的结果。"""
        assert isinstance(payload, UndoInput)
        return await undo().undo(scope, payload.undo_id)

    async def run_resolve(scope: Scope, payload: BaseModel,
                          ctx: CommandContext) -> CommandResult:
        """拍板：只记结论，不办事。"""
        assert isinstance(payload, ResolveInput)
        await gate().resolve(scope, payload.decision_id, approved=payload.approved)
        return CommandResult(ok=True, data={
            "decision_id": payload.decision_id,
            "resolution": "approved" if payload.approved else "rejected"})

    return [
        CommandSpec(
            name="governance.undo", input_model=UndoInput, handler=run_undo,
            form=replace(form_from_model(UndoInput, section=SECTION),
                         list_query="governance.undoables"),
            effect=EffectClass.OWNER_DOMAIN, change="modify", undoable=False,
            title={"zh": "撤回一次改动", "en": "Undo a change"}),
        CommandSpec(
            name="governance.resolve_decision", input_model=ResolveInput,
            handler=run_resolve,
            form=replace(form_from_model(ResolveInput, section=SECTION),
                         list_query="governance.pending_decisions"),
            effect=EffectClass.OWNER_DOMAIN, change="modify", undoable=False,
            title={"zh": "对一件待定拍板", "en": "Decide a pending item"}),
    ]


def _pending_row(d: PendingDecision, *, v2: bool) -> dict[str, object]:
    """「等我」的一项转 JSON：第一版恰好四个键；第二版另加五个键，总在（没有值为 None）。"""
    row: dict[str, object] = {"decision_id": d.decision_id, "summary": d.summary,
                              "created_at": stamp(d.created_at),
                              "commission_id": d.commission_id}
    if v2:
        row |= {"wait_until": None if d.wait_until is None else stamp(d.wait_until),
                "on_silence": d.on_silence, "basis": d.basis, "draft_ref": d.draft_ref,
                "action": d.action}
    return row


def query_specs(*, gov: Provider[GovernanceService], undo: Provider[GovernedUndo],
                v2: bool = False) -> list[QuerySpec]:
    """治理的三条查询：留痕翻页、等我定的事、还能撤的改动。

    ``v2`` 为真（第二版生效）时「等我」每项多五个键（契约稿第 10.3 节）；关着时形状逐字不变。
    """

    async def records(scope: Scope, params: BaseModel) -> dict[str, object]:
        """留痕新的在前；满一页才给 ``next_after``。"""
        assert isinstance(params, RecordsParams)
        rows = await gov().records(scope, after=params.after, limit=params.limit)
        return {
            "records": [{"id": r.id, "at": stamp(r.at),
                         "actor": {"kind": r.actor.kind, "id": r.actor.id},
                         "action": r.action, "summary": r.summary, "undo_id": r.undo_id,
                         "verdict": r.verdict}
                        for r in rows],
            "next_after": rows[-1].id if len(rows) == params.limit else None}

    async def pending(scope: Scope, params: BaseModel) -> dict[str, object]:
        """还在等主人定的事。"""
        rows = await gov().pending_decisions(scope)
        return {"decisions": [_pending_row(d, v2=v2) for d in rows]}

    async def undoables(scope: Scope, params: BaseModel) -> dict[str, object]:
        """还能撤的改动，新的在前。"""
        rows = await undo().available(scope)
        return {"undoables": [{"undo_id": e.id, "summary": e.summary,
                               "created_at": stamp(e.created_at),
                               "expires_at": stamp(e.expires_at)} for e in rows]}

    return [
        QuerySpec(name="governance.records", params_model=RecordsParams, handler=records),
        QuerySpec(name="governance.pending_decisions", params_model=NoParams,
                  handler=pending),
        QuerySpec(name="governance.undoables", params_model=NoParams, handler=undoables),
    ]
