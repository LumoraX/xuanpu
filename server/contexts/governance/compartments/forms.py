"""隔间的领域命令、表单与查询（O3，W4-0 契约稿第 12.2 节）。

登记两条命令与两条查询：
- ``compartments.respond_assignment``（``matters`` 栏，``OUTWARD``，声明 ``facts`` 钩子）：成员回应
  组织交办（接下/推掉/商量改期/交付成果），载荷经纯函数固定模板剥离私事理由，经 ``FederationOutbox``
  签名发回组织；
- ``compartments.exit``（``connections`` 栏，``OWNER_DOMAIN``，``touches={"federation"}``，不可撤回）：
  只许个人主人本人执行，退出组织隔间并清理工作缓存（如有互联绑定，同步发 ``member.leave``，对方离线
  也不阻断本地立即退出清理）；
- ``compartments.list``：列出个人主人的隔间台账；
- ``compartments.org_goals``：查询某个组织隔间内与本人席位相关的组织目标。
"""

from __future__ import annotations

from dataclasses import replace
from typing import TYPE_CHECKING, Any, Literal

from pydantic import BaseModel, ConfigDict, Field

from server.contexts.governance.compartments.domain.model import (
    AssignmentAction,
    build_assignment_update_payload,
)
from server.kernel.commands import CommandResult, CommandSpec, QuerySpec
from server.kernel.errors import InvalidRequestError, NotFoundError, PermissionDeniedError
from server.kernel.federation.ports import BindingId, BindingInactive
from server.kernel.forms import form_from_model
from server.kernel.gate.ports import Counterparty, EffectClass, GateFacts
from server.kernel.scope import OwnerInactive

if TYPE_CHECKING:
    from collections.abc import Callable

    from server.contexts.governance.compartments.application.service import CompartmentsService
    from server.contexts.governance.compartments_api import CompartmentRecord
    from server.contexts.organization.api import OrganizationApi
    from server.kernel.commands import CommandContext
    from server.kernel.federation.ports import FederationOutbox, MembershipRegistry
    from server.kernel.scope import Scope, ScopeIssuer

__all__ = [
    "ExitCompartmentInput",
    "ListCompartmentsParams",
    "OrgGoalsParams",
    "RespondAssignmentInput",
    "command_specs",
    "compartment_view",
    "query_specs",
]

class RespondAssignmentInput(BaseModel):
    """成员回应组织交办的入参（固定结构化字段，不收私事理由原文）。"""

    model_config = ConfigDict(extra="forbid")

    realm_id: str = Field(
        min_length=1,
        json_schema_extra={"label": {"zh": "组织隔间", "en": "Organization compartment"}},
    )
    assignment_id: str = Field(
        min_length=1,
        json_schema_extra={"label": {"zh": "交办编号", "en": "Assignment ID"}},
    )
    action: AssignmentAction = Field(
        json_schema_extra={
            "label": {"zh": "回应动作", "en": "Response action"},
            "kind": "select",
            "options": ["accepted", "declined", "reschedule", "deliver"],
        }
    )
    proposed_time: str | None = Field(
        None,
        json_schema_extra={"label": {"zh": "建议时间", "en": "Proposed time"}},
    )
    outcome_summary: str | None = Field(
        None,
        json_schema_extra={"label": {"zh": "成果摘要", "en": "Outcome summary"}},
    )
    artifact_ids: str = Field(
        "",
        json_schema_extra={"label": {"zh": "成果文件编号（逗号分隔）", "en": "Artifact IDs (comma-separated)"}},
    )


class ExitCompartmentInput(BaseModel):
    """退出组织隔间的入参（只许个人主人本人）。"""

    model_config = ConfigDict(extra="forbid")

    realm_id: str = Field(
        min_length=1,
        json_schema_extra={"label": {"zh": "隔间编号", "en": "Compartment realm ID"}},
    )
    purge_cache: bool = Field(
        True,
        json_schema_extra={"label": {"zh": "同时清理工作缓存", "en": "Purge org work cache"}},
    )


class ListCompartmentsParams(BaseModel):
    """列隔间的查询参数。"""

    model_config = ConfigDict(extra="forbid")

    include_exited: bool = False


class OrgGoalsParams(BaseModel):
    """查组织目标的查询参数。"""

    model_config = ConfigDict(extra="forbid")

    realm_id: str = Field(min_length=1)


def compartment_view(record: CompartmentRecord) -> dict[str, Any]:
    """将 ``CompartmentRecord`` 转为对外 JSON 字典。"""
    return {
        "realm_id": record.compartment.realm_id,
        "compartment": f"realm:{record.compartment.realm_id}",
        "display_name": record.display_name,
        "kind": record.kind,
        "binding_id": None if record.binding_id is None else str(record.binding_id),
        "org_owner_id": None if record.org_owner_id is None else str(record.org_owner_id),
        "state": record.state,
        "opened_at": record.opened_at.isoformat(),
        "exited_at": None if record.exited_at is None else record.exited_at.isoformat(),
        "cache_purged_at": (
            None if record.cache_purged_at is None else record.cache_purged_at.isoformat()
        ),
    }


def _require_person_owner(scope: Scope) -> None:
    """只许个人主人本人执行敏感隔间操作（拒绝管家/系统/非本人）。"""
    if scope.actor.kind != "owner" or scope.actor.id != scope.owner_id:
        raise PermissionDeniedError("只有主人本人能退出组织隔间")


def _split_ids(raw: str) -> list[str]:
    """把逗号分隔的编号串拆成去空白列表。"""
    return [part.strip() for part in raw.split(",") if part.strip()]


def _reply_word(action: AssignmentAction) -> Literal["accepted", "declined", "tentative"] | None:
    """将回应动作映射为闸门 ``GateFacts.reply``。"""
    if action == "accepted":
        return "accepted"
    if action == "declined":
        return "declined"
    if action == "reschedule":
        return "tentative"
    return None


async def _respond_assignment_facts(
    svc: CompartmentsService,
    scope: Scope,
    model: BaseModel,
) -> GateFacts:
    """为 ``compartments.respond_assignment`` 构造闸门事实（过闸前先校隔间与载荷）。"""
    assert isinstance(model, RespondAssignmentInput)
    rec = await svc.get_compartment(scope, model.realm_id)
    if rec is None or rec.state != "active":
        raise InvalidRequestError(f"隔间 {model.realm_id} 不存在或已退出")
    if rec.binding_id is None:
        raise InvalidRequestError(f"隔间 {model.realm_id} 未绑定组织互联，不能回传组织")
    # 过闸前先用纯函数校验并清洗载荷，防止不合法的改期时间或夹杂私事的话过闸
    _topic, payload = build_assignment_update_payload(
        assignment_id=model.assignment_id,
        action=model.action,
        proposed_time=model.proposed_time,
        artifact_ids=_split_ids(model.artifact_ids),
        outcome_summary=model.outcome_summary,
    )
    party = Counterparty(contact_id=str(rec.binding_id), said_as=rec.display_name)
    content = str(payload.get("outcome_summary") or payload.get("proposed_time") or payload["state"])
    return GateFacts(
        counterparty=(party,),
        channel="message",
        content=(content,),
        reply=_reply_word(model.action),
    )


async def _run_respond_assignment(
    svc: CompartmentsService,
    box: FederationOutbox | None,
    scope: Scope,
    model: BaseModel,
    ctx: CommandContext,
) -> CommandResult:
    """经互联发件箱回传结构化交办状态或成果（已剥离私事理由）。"""
    assert isinstance(model, RespondAssignmentInput)
    rec = await svc.get_compartment(scope, model.realm_id)
    if rec is None or rec.state != "active" or rec.binding_id is None:
        return CommandResult(ok=False, data={}, reason="该组织隔间不存在、已退出或未绑定互联")
    topic, payload = build_assignment_update_payload(
        assignment_id=model.assignment_id,
        action=model.action,
        proposed_time=model.proposed_time,
        artifact_ids=_split_ids(model.artifact_ids),
        outcome_summary=model.outcome_summary,
    )
    if box is None:
        return CommandResult(ok=False, data={}, reason="互联发件箱未接通，暂不能回传组织")
    idem = ctx.idempotency_key or f"asg:{model.assignment_id}:{model.action}:{ctx.decision_id}"
    envelope_id = await box.send(
        scope,
        BindingId(str(rec.binding_id)),
        topic=topic,
        payload=payload,
        idempotency_key=idem,
    )
    return CommandResult(
        ok=True,
        data={
            "realm_id": model.realm_id,
            "assignment_id": model.assignment_id,
            "topic": topic,
            "state": payload["state"],
            "envelope_id": envelope_id,
        },
        receipt_ref=envelope_id,
    )


def _respond_assignment_spec(
    service: Callable[[], CompartmentsService],
    outbox: Callable[[], FederationOutbox | None],
) -> CommandSpec:
    """构造 ``compartments.respond_assignment`` 命令规范（``OUTWARD``，走闸门）。"""

    async def respond_facts(scope: Scope, model: BaseModel) -> GateFacts:
        """委托构造闸门事实。"""
        return await _respond_assignment_facts(service(), scope, model)

    async def run_respond(
        scope: Scope,
        model: BaseModel,
        ctx: CommandContext,
    ) -> CommandResult:
        """委托执行交办回应。"""
        return await _run_respond_assignment(service(), outbox(), scope, model, ctx)

    return CommandSpec(
        name="compartments.respond_assignment",
        input_model=RespondAssignmentInput,
        handler=run_respond,
        form=form_from_model(RespondAssignmentInput, section="matters"),
        effect=EffectClass.OUTWARD,
        change="create",
        target_field="realm_id",
        undoable=False,
        facts=respond_facts,
        title={"zh": "回应组织交办", "en": "Respond to organization assignment"},
    )


def _exit_compartment_spec(
    service: Callable[[], CompartmentsService],
    registry: Callable[[], MembershipRegistry | None],
) -> CommandSpec:
    """构造 ``compartments.exit`` 命令规范（仅限个人主人本人，不可撤回）。"""

    async def run_exit(
        scope: Scope,
        model: BaseModel,
        ctx: CommandContext,
    ) -> CommandResult:
        """退出组织隔间：立即本地标记退出并清理缓存；有互联绑定则尽最大努力告知对方。"""
        assert isinstance(model, ExitCompartmentInput)
        _require_person_owner(scope)
        rec = await service().get_compartment(scope, model.realm_id)
        if rec is None:
            raise NotFoundError(f"隔间 {model.realm_id} 不存在")
        exited = await service().exit_compartment(
            scope, model.realm_id, purge_cache=model.purge_cache
        )
        # 本地保护不依赖对方在线：尽力发 member.leave，对方已退或离线不阻断本地完成（设计稿 7.1）
        leave_notified = await _notify_leave(scope, exited.binding_id, registry())
        return CommandResult(
            ok=True,
            data={"compartment": compartment_view(exited), "leave_notified": leave_notified},
        )

    exit_form = replace(
        form_from_model(ExitCompartmentInput, section="connections"),
        list_query="compartments.list",
    )
    return CommandSpec(
        name="compartments.exit",
        input_model=ExitCompartmentInput,
        handler=run_exit,
        form=exit_form,
        effect=EffectClass.OWNER_DOMAIN,
        change="modify",
        touches=frozenset({"federation"}),
        undoable=False,
        title={"zh": "退出组织隔间", "en": "Exit organization compartment"},
    )


async def _notify_leave(
    scope: Scope,
    binding_id: BindingId | None,
    reg: MembershipRegistry | None,
) -> bool:
    """尽力经互联通知组织侧成员已退出；对方已退或离线不阻断本地退出。"""
    if binding_id is None or reg is None:
        return False
    try:
        await reg.leave(scope, binding_id, reason="member_exit")
        return True
    except BindingInactive:
        return True
    except OSError:
        return False


def command_specs(
    *,
    service: Callable[[], CompartmentsService],
    outbox: Callable[[], FederationOutbox | None],
    registry: Callable[[], MembershipRegistry | None],
) -> list[CommandSpec]:
    """隔间的两条领域命令（全部带 ``FormSpec``）。"""
    return [
        _respond_assignment_spec(service, outbox),
        _exit_compartment_spec(service, registry),
    ]


def query_specs(
    *,
    service: Callable[[], CompartmentsService],
    org_api: Callable[[], OrganizationApi | None],
    issuer: Callable[[], ScopeIssuer],
) -> list[QuerySpec]:
    """隔间的两条查询：列隔间、查与本人席位相关的组织目标。"""

    async def list_compartments(scope: Scope, params: BaseModel) -> dict[str, Any]:
        """列出本主人的组织隔间。"""
        assert isinstance(params, ListCompartmentsParams)
        rows = await service().list_compartments(scope, include_exited=params.include_exited)
        return {"compartments": [compartment_view(r) for r in rows]}

    async def org_goals(scope: Scope, params: BaseModel) -> dict[str, Any]:
        """读取该组织隔间内与本人席位相关的组织目标（不暴露其他席位或无关目标）。"""
        assert isinstance(params, OrgGoalsParams)
        rec = await service().get_compartment(scope, params.realm_id)
        if rec is None or rec.state != "active":
            raise NotFoundError(f"隔间 {params.realm_id} 不存在或已退出")
        if rec.org_owner_id is None or rec.binding_id is None:
            return {"realm_id": params.realm_id, "goals": []}
        api = org_api()
        if api is None:
            return {"realm_id": params.realm_id, "goals": []}
        try:
            org_scope = await issuer().system(rec.org_owner_id, actor_id="compartments.org_goals")
        except OwnerInactive:
            return {"realm_id": params.realm_id, "goals": []}
        goals = await api.goals_for_member(org_scope, rec.binding_id)
        return {
            "realm_id": params.realm_id,
            "org_owner_id": str(rec.org_owner_id),
            "goals": [
                {
                    "goal_id": str(g.goal_id),
                    "title": g.title,
                    "why": g.why,
                    "deadline": g.deadline.isoformat(),
                    "responsible_seat_id": str(g.responsible_seat_id),
                    "criteria": g.criteria,
                    "priority": g.priority,
                    "state": g.state,
                }
                for g in goals
            ],
        }

    return [
        QuerySpec("compartments.list", ListCompartmentsParams, list_compartments),
        QuerySpec("compartments.org_goals", OrgGoalsParams, org_goals),
    ]
