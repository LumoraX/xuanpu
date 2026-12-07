"""组织上下文第三版的领域命令、查询与声明式表单（W4-0 契约稿第 12.2 节；O2 设计稿第 4 节）。

八条命令均配中英双语 ``FormSpec`` 落入「更多」现有十栏（``connections``、``people``、``matters``、
``settings``）：
- ``organization.create``（``OWNER_DOMAIN``，``touches={"federation"}``，只许个人主人本人）；
- ``organization.upsert_seat`` / ``handover_seat`` / ``set_goal`` / ``retire_goal`` /
  ``upsert_rule`` / ``subscribe_event``（``APPROVAL``，``touches={"org_policy"}``，只许组织唯一管理员）；
- ``organization.dispatch_seat``（``OWNER_DOMAIN``，组织管理员与组织管家均可调）。
四条查询：``organization.seats``、``organization.goals``、``organization.rules``、
``organization.assignments``。
"""

from __future__ import annotations

from dataclasses import replace
from datetime import date, datetime  # noqa: TC003 —— pydantic 运行时解析注解
from typing import TYPE_CHECKING, Any, Literal

from pydantic import BaseModel, ConfigDict, Field
from ulid import ULID

from server.contexts.organization.api import (
    Goal,
    GoalId,
    Seat,
    SeatHolderKind,  # noqa: TC001 —— pydantic 运行时解析注解
    SeatId,
)
from server.contexts.organization.v3.domain.rules import EventSubscription, OrgRule
from server.kernel.commands import CommandResult, CommandSpec, QuerySpec
from server.kernel.errors import PermissionDeniedError
from server.kernel.federation.ports import BindingId
from server.kernel.forms import form_from_model
from server.kernel.gate.ports import EffectClass

if TYPE_CHECKING:
    from collections.abc import Awaitable, Callable

    from server.contexts.organization.api import Assignment
    from server.contexts.organization.v3.adapters.documents import AssignmentRecord
    from server.contexts.organization.v3.application.service import OrganizationService
    from server.contexts.organization.v3.domain.seats import SeatState
    from server.kernel.commands import Change, CommandContext
    from server.kernel.scope import Scope

_FORBID = ConfigDict(extra="forbid")


def _label(zh: str, en: str) -> dict[str, Any]:
    """字段中英双语标签。"""
    return {"label": {"zh": zh, "en": en}}


def _ref(zh: str, en: str, target: str) -> dict[str, Any]:
    """引用控件标签。"""
    return {"label": {"zh": zh, "en": en}, "ref": target}


def _parse_csv(raw: str) -> tuple[str, ...]:
    """逗号/顿号分隔字符串拆为去空元组。"""
    normalized = raw.replace("，", ",").replace("、", ",")
    return tuple(part.strip() for part in normalized.split(",") if part.strip())


def _require_owner_actor(scope: Scope, message: str) -> None:
    """只许主人本人（或组织唯一管理员）亲手调，拒绝管家/外来代理。"""
    if scope.actor.kind != "owner":
        raise PermissionDeniedError(message)


# ---- 命令入参模型 ----


class CreateOrgInput(BaseModel):
    """个人主人新建一家组织玄圃。"""

    model_config = _FORBID

    display_name: str = Field(min_length=1, max_length=200,
                              json_schema_extra=_label("组织名称", "Organization name"))
    locale: str = Field("zh-CN", max_length=16,
                        json_schema_extra=_label("语言", "Locale"))
    timezone: str = Field("Asia/Shanghai", max_length=64,
                          json_schema_extra=_label("时区", "Timezone"))


class UpsertSeatInput(BaseModel):
    """新建或更新组织席位。"""

    model_config = _FORBID

    seat_id: str | None = Field(None, max_length=64,
                                json_schema_extra=_label("席位编号（留空自动生成）", "Seat ID (optional)"))
    name: str = Field(min_length=1, max_length=200,
                      json_schema_extra=_label("席位名称", "Seat name"))
    responsibility: str = Field("", max_length=200,
                                json_schema_extra=_label("负责什么", "Responsibility"))
    sla_hours: int = Field(24, ge=1, le=720,
                           json_schema_extra=_label("响应时限（小时）", "SLA (hours)"))
    permissions: str = Field("", max_length=500,
                             json_schema_extra=_label("权限类别（逗号分隔）", "Permissions (comma-separated)"))
    holder_kind: SeatHolderKind = Field(
        json_schema_extra=_label("坐席方式", "Holder kind"),
    )
    member_binding_id: str | None = Field(
        None, max_length=64, json_schema_extra=_label("成员绑定编号", "Member binding ID"),
    )
    artisan_id: str | None = Field(
        None, max_length=120, json_schema_extra=_label("匠人标识", "Artisan ID"),
    )
    is_approver: bool = Field(False, json_schema_extra=_label("是否为审批席位", "Approver seat"))


class HandoverSeatInput(BaseModel):
    """给席位换人或切换坐席形态（保留历史交办）。"""

    model_config = _FORBID

    seat_id: str = Field(min_length=1, max_length=64,
                         json_schema_extra=_ref("哪一个席位", "Seat", "organization.seat"))
    holder_kind: SeatHolderKind = Field(
        json_schema_extra=_label("新的坐席方式", "New holder kind"),
    )
    member_binding_id: str | None = Field(
        None, max_length=64, json_schema_extra=_label("新成员绑定编号", "New member binding ID"),
    )
    artisan_id: str | None = Field(
        None, max_length=120, json_schema_extra=_label("新匠人标识", "New artisan ID"),
    )


class SetGoalInput(BaseModel):
    """新建或更新一条组织目标（同时生效 ≤ 5 条）。"""

    model_config = _FORBID

    goal_id: str | None = Field(None, max_length=64,
                                json_schema_extra=_label("目标编号（留空自动生成）", "Goal ID (optional)"))
    title: str = Field(min_length=1, max_length=120,
                       json_schema_extra=_label("目标是什么", "Goal title"))
    why: str = Field(min_length=1, max_length=300,
                     json_schema_extra=_label("为什么", "Why"))
    deadline: date = Field(json_schema_extra=_label("期限", "Deadline"))
    responsible_seat_id: str = Field(
        min_length=1, max_length=64,
        json_schema_extra=_ref("负责席位", "Responsible seat", "organization.seat"),
    )
    criteria: str | None = Field(None, max_length=300,
                                 json_schema_extra=_label("怎么算达成（可选）", "Criteria (optional)"))
    priority: int = Field(3, ge=1, le=5,
                          json_schema_extra=_label("优先级（1 最高）", "Priority (1 highest)"))


class RetireGoalInput(BaseModel):
    """停用一条组织目标。"""

    model_config = _FORBID

    goal_id: str = Field(min_length=1, max_length=64,
                         json_schema_extra=_ref("要停用的目标", "Goal to retire", "organization.goal"))


class UpsertRuleInput(BaseModel):
    """新建或更新一条组织制度。"""

    model_config = _FORBID

    rule_id: str | None = Field(None, max_length=64,
                                json_schema_extra=_label("制度编号（留空自动生成）", "Rule ID (optional)"))
    action_category: str = Field(min_length=1, max_length=120,
                                 json_schema_extra=_label("动作或审批类别", "Action category"))
    approver_seat_id: str | None = Field(
        None, max_length=64,
        json_schema_extra=_ref("负责审批的席位（留空回落管理员）", "Approver seat (optional)",
                               "organization.seat"),
    )
    allow_member_artisans: bool = Field(
        False, json_schema_extra=_label("允许成员用自有匠人", "Allow member artisans"),
    )
    max_amount: float | None = Field(
        None, ge=0, json_schema_extra=_label("席位审批限额（可选）", "Max amount (optional)"),
    )
    description: str = Field("", max_length=200,
                             json_schema_extra=_label("说明", "Description"))


class SubscribeEventInput(BaseModel):
    """管理员显式开启一条外部系统事件订阅。"""

    model_config = _FORBID

    subscription_id: str | None = Field(
        None, max_length=64,
        json_schema_extra=_label("订阅编号（留空自动生成）", "Subscription ID (optional)"),
    )
    source: str = Field(min_length=1, max_length=120,
                        json_schema_extra=_label("来源系统（如 feishu / google）", "Source system"))
    event_type: str = Field(min_length=1, max_length=120,
                            json_schema_extra=_label("事件类型", "Event type"))
    target_seat_id: str = Field(
        min_length=1, max_length=64,
        json_schema_extra=_ref("交办处理席位", "Target seat", "organization.seat"),
    )
    enabled: bool = Field(True, json_schema_extra=_label("是否启用", "Enabled"))
    description: str = Field("", max_length=200,
                             json_schema_extra=_label("说明", "Description"))


class DispatchSeatInput(BaseModel):
    """派一件交办到指定席位（管理员与组织管家均可调）。"""

    model_config = _FORBID

    seat_id: str = Field(min_length=1, max_length=64,
                         json_schema_extra=_ref("目标席位", "Seat", "organization.seat"))
    brief: str = Field(min_length=1, max_length=500,
                       json_schema_extra=_label("交办内容", "Brief"))
    commission_id: str | None = Field(None, max_length=64,
                                      json_schema_extra=_label("关联委托编号（可选）", "Commission ID"))
    due_at: datetime | None = Field(None, json_schema_extra=_label("截止时间（可选）", "Due at"))


# ---- 查询入参模型 ----


class EmptyParams(BaseModel):
    """无额外参数的查询入参。"""

    model_config = _FORBID


class GoalsQueryParams(BaseModel):
    """``organization.goals`` 查询参数。"""

    model_config = _FORBID

    member_binding_id: str | None = None


class AssignmentsQueryParams(BaseModel):
    """``organization.assignments`` 查询参数。"""

    model_config = _FORBID

    seat_id: str | None = None


# ---- JSON 视图序列化 ----


def seat_view(state: SeatState) -> dict[str, Any]:
    """席位 JSON 视图。"""
    s = state.seat
    return {
        "seat_id": str(s.seat_id),
        "name": s.name,
        "responsibility": s.responsibility,
        "sla_hours": s.sla_hours,
        "permissions": list(s.permissions),
        "holder_kind": s.holder_kind,
        "member_binding_id": None if s.member_binding_id is None else str(s.member_binding_id),
        "artisan_id": s.artisan_id,
        "is_approver": s.is_approver,
        "vacant": state.vacant,
        "vacant_reason": state.vacant_reason,
    }


def goal_view(goal: Goal) -> dict[str, Any]:
    """组织目标 JSON 视图（绝无成员打分/排名字段）。"""
    return {
        "goal_id": str(goal.goal_id),
        "title": goal.title,
        "why": goal.why,
        "deadline": goal.deadline.isoformat(),
        "responsible_seat_id": str(goal.responsible_seat_id),
        "criteria": goal.criteria,
        "priority": goal.priority,
        "state": goal.state,
    }


def rule_view(rule: OrgRule) -> dict[str, Any]:
    """组织制度 JSON 视图。"""
    return {
        "rule_id": rule.rule_id,
        "action_category": rule.action_category,
        "approver_seat_id": None if rule.approver_seat_id is None else str(rule.approver_seat_id),
        "allow_member_artisans": rule.allow_member_artisans,
        "max_amount": rule.max_amount,
        "description": rule.description,
    }


def subscription_view(sub: EventSubscription) -> dict[str, Any]:
    """外部事件订阅 JSON 视图。"""
    return {
        "subscription_id": sub.subscription_id,
        "source": sub.source,
        "event_type": sub.event_type,
        "target_seat_id": str(sub.target_seat_id),
        "enabled": sub.enabled,
        "enabled_by_admin_id": sub.enabled_by_admin_id,
        "description": sub.description,
    }


def assignment_view(item: Assignment, rec: AssignmentRecord | None = None) -> dict[str, Any]:
    """交办 JSON 视图。"""
    data: dict[str, Any] = {
        "assignment_id": str(item.assignment_id),
        "seat_id": str(item.seat_id),
        "commission_id": item.commission_id,
        "brief": item.brief,
        "state": item.state,
        "due_at": None if item.due_at is None else item.due_at.isoformat(),
        "artifact_ids": list(item.artifact_ids),
        "outcome_summary": item.outcome_summary,
    }
    if rec is not None:
        data["suspended"] = rec.suspended
        data["escalated_to_admin"] = rec.escalated_to_admin
        data["note"] = rec.note
    return data


# ---- 命令处理与规格 ----


class OrganizationCommands:
    """组织上下文八条领域命令的处理函数集合。"""

    def __init__(self, service: Callable[[], OrganizationService]) -> None:
        """注入组织服务的延迟取法。"""
        self._service = service

    async def create(self, scope: Scope, payload: BaseModel, ctx: CommandContext) -> CommandResult:
        """个人主人创建组织玄圃。"""
        assert isinstance(payload, CreateOrgInput)
        _require_owner_actor(scope, "只有个人主人本人可以创建组织玄圃")
        org_id = await self._service().create_organization(
            scope, display_name=payload.display_name, locale=payload.locale,
            timezone=payload.timezone,
        )
        return CommandResult(ok=True, data={
            "org_owner_id": str(org_id),
            "display_name": payload.display_name.strip(),
            "locale": payload.locale,
            "timezone": payload.timezone,
        })

    async def upsert_seat(self, scope: Scope, payload: BaseModel,
                          ctx: CommandContext) -> CommandResult:
        """组织管理员新建或更新席位。"""
        assert isinstance(payload, UpsertSeatInput)
        _require_owner_actor(scope, "只有组织唯一管理员可以增改席位")
        sid = SeatId(payload.seat_id.strip() if payload.seat_id else f"seat_{ULID()}")
        binding = (
            BindingId(payload.member_binding_id.strip())
            if payload.member_binding_id and payload.member_binding_id.strip()
            else None
        )
        artisan = payload.artisan_id.strip() if payload.artisan_id and payload.artisan_id.strip() else None
        seat = Seat(
            seat_id=sid,
            name=payload.name.strip(),
            responsibility=payload.responsibility.strip(),
            sla_hours=payload.sla_hours,
            permissions=_parse_csv(payload.permissions),
            holder_kind=payload.holder_kind,
            member_binding_id=binding,
            artisan_id=artisan,
            is_approver=payload.is_approver,
        )
        saved = await self._service().upsert_seat(scope, seat)
        return CommandResult(ok=True, data={"seat_id": str(saved.seat_id), "name": saved.name,
                                            "holder_kind": saved.holder_kind,
                                            "is_approver": saved.is_approver})

    async def handover_seat(self, scope: Scope, payload: BaseModel,
                            ctx: CommandContext) -> CommandResult:
        """组织管理员交接席位。"""
        assert isinstance(payload, HandoverSeatInput)
        _require_owner_actor(scope, "只有组织唯一管理员可以交接席位")
        binding = (
            BindingId(payload.member_binding_id.strip())
            if payload.member_binding_id and payload.member_binding_id.strip()
            else None
        )
        artisan = payload.artisan_id.strip() if payload.artisan_id and payload.artisan_id.strip() else None
        moved = await self._service().handover_seat(
            scope,
            SeatId(payload.seat_id),
            holder_kind=payload.holder_kind,
            member_binding_id=binding,
            artisan_id=artisan,
        )
        return CommandResult(ok=True, data={
            "seat_id": str(moved.seat_id),
            "name": moved.name,
            "holder_kind": moved.holder_kind,
            "member_binding_id": (
                None if moved.member_binding_id is None else str(moved.member_binding_id)
            ),
            "artisan_id": moved.artisan_id,
        })

    async def set_goal(self, scope: Scope, payload: BaseModel,
                       ctx: CommandContext) -> CommandResult:
        """组织管理员设置或更新目标（生效 ≤ 5 条）。"""
        assert isinstance(payload, SetGoalInput)
        _require_owner_actor(scope, "只有组织唯一管理员可以设置组织目标")
        gid = GoalId(payload.goal_id.strip() if payload.goal_id else f"goal_{ULID()}")
        goal = Goal(
            goal_id=gid,
            title=payload.title.strip(),
            why=payload.why.strip(),
            deadline=payload.deadline,
            responsible_seat_id=SeatId(payload.responsible_seat_id),
            criteria=payload.criteria.strip() if payload.criteria else None,
            priority=payload.priority,
            state="active",
        )
        saved = await self._service().set_goal(scope, goal)
        return CommandResult(ok=True, data=goal_view(saved))

    async def retire_goal(self, scope: Scope, payload: BaseModel,
                          ctx: CommandContext) -> CommandResult:
        """组织管理员停用一条组织目标。"""
        assert isinstance(payload, RetireGoalInput)
        _require_owner_actor(scope, "只有组织唯一管理员可以停用组织目标")
        retired = await self._service().retire_goal(scope, GoalId(payload.goal_id))
        return CommandResult(ok=True, data=goal_view(retired))

    async def upsert_rule(self, scope: Scope, payload: BaseModel,
                          ctx: CommandContext) -> CommandResult:
        """组织管理员增改组织制度。"""
        assert isinstance(payload, UpsertRuleInput)
        _require_owner_actor(scope, "只有组织唯一管理员可以修改组织制度")
        rid = payload.rule_id.strip() if payload.rule_id else f"rule_{ULID()}"
        approver = (
            SeatId(payload.approver_seat_id.strip())
            if payload.approver_seat_id and payload.approver_seat_id.strip()
            else None
        )
        rule = OrgRule(
            rule_id=rid,
            action_category=payload.action_category.strip(),
            approver_seat_id=approver,
            allow_member_artisans=payload.allow_member_artisans,
            max_amount=payload.max_amount,
            description=payload.description.strip(),
        )
        saved = await self._service().upsert_rule(scope, rule)
        return CommandResult(ok=True, data=rule_view(saved))

    async def subscribe_event(self, scope: Scope, payload: BaseModel,
                              ctx: CommandContext) -> CommandResult:
        """组织管理员显式开启外部系统事件订阅。"""
        assert isinstance(payload, SubscribeEventInput)
        _require_owner_actor(scope, "只有组织唯一管理员可以开启外部事件订阅")
        sub_id = payload.subscription_id.strip() if payload.subscription_id else f"sub_{ULID()}"
        sub = EventSubscription(
            subscription_id=sub_id,
            source=payload.source.strip(),
            event_type=payload.event_type.strip(),
            target_seat_id=SeatId(payload.target_seat_id),
            enabled=payload.enabled,
            enabled_by_admin_id=scope.actor.id,
            description=payload.description.strip(),
        )
        saved = await self._service().subscribe_event(scope, sub)
        return CommandResult(ok=True, data=subscription_view(saved))

    async def dispatch_seat(self, scope: Scope, payload: BaseModel,
                            ctx: CommandContext) -> CommandResult:
        """派一件交办到指定席位（管理员与组织管家均可调）。"""
        assert isinstance(payload, DispatchSeatInput)
        asg = await self._service().dispatch_to_seat(
            scope,
            seat_id=SeatId(payload.seat_id),
            brief=payload.brief,
            commission_id=payload.commission_id,
            due_at=payload.due_at,
        )
        return CommandResult(ok=True, data=assignment_view(asg))


def _spec(
    name: str,
    model: type[BaseModel],
    handler: Callable[[Scope, BaseModel, CommandContext], Awaitable[CommandResult]],
    title: tuple[str, str],
    *,
    section: Literal["connections", "people", "matters", "settings"],
    list_query: str | None,
    effect: EffectClass,
    change: Change,
    touches: frozenset[Literal["soul", "grant", "setting", "plugin", "federation", "org_policy"]],
) -> CommandSpec:
    """构造一条组织领域命令规格及其双语声明式表单。"""
    form = form_from_model(model, section=section)
    if list_query is not None:
        form = replace(form, list_query=list_query)
    return CommandSpec(
        name=name,
        input_model=model,
        handler=handler,
        form=form,
        effect=effect,
        change=change,
        touches=touches,
        undoable=False,
        title={"zh": title[0], "en": title[1]},
    )


def command_specs(commands: OrganizationCommands) -> list[CommandSpec]:
    """本线八条领域命令（W4-0 契约稿第 12.2 节）。"""
    c = commands
    return [
        _spec(
            "organization.create", CreateOrgInput, c.create,
            ("新建组织玄圃", "Create an organization"),
            section="connections", list_query=None,
            effect=EffectClass.OWNER_DOMAIN, change="create",
            touches=frozenset({"federation"}),
        ),
        _spec(
            "organization.upsert_seat", UpsertSeatInput, c.upsert_seat,
            ("新建或修改席位", "Create or update a seat"),
            section="people", list_query="organization.seats",
            effect=EffectClass.APPROVAL, change="modify",
            touches=frozenset({"org_policy"}),
        ),
        _spec(
            "organization.handover_seat", HandoverSeatInput, c.handover_seat,
            ("给席位换人交接", "Hand over a seat"),
            section="people", list_query="organization.seats",
            effect=EffectClass.APPROVAL, change="modify",
            touches=frozenset({"org_policy"}),
        ),
        _spec(
            "organization.set_goal", SetGoalInput, c.set_goal,
            ("设置组织目标", "Set an organization goal"),
            section="matters", list_query="organization.goals",
            effect=EffectClass.APPROVAL, change="modify",
            touches=frozenset({"org_policy"}),
        ),
        _spec(
            "organization.retire_goal", RetireGoalInput, c.retire_goal,
            ("停用组织目标", "Retire an organization goal"),
            section="matters", list_query="organization.goals",
            effect=EffectClass.APPROVAL, change="modify",
            touches=frozenset({"org_policy"}),
        ),
        _spec(
            "organization.upsert_rule", UpsertRuleInput, c.upsert_rule,
            ("设置组织制度", "Set an organization rule"),
            section="settings", list_query="organization.rules",
            effect=EffectClass.APPROVAL, change="modify",
            touches=frozenset({"org_policy"}),
        ),
        _spec(
            "organization.subscribe_event", SubscribeEventInput, c.subscribe_event,
            ("订阅外部系统事件", "Subscribe to an external system event"),
            section="settings", list_query="organization.rules",
            effect=EffectClass.APPROVAL, change="create",
            touches=frozenset({"org_policy"}),
        ),
        _spec(
            "organization.dispatch_seat", DispatchSeatInput, c.dispatch_seat,
            ("派活到组织席位", "Dispatch work to a seat"),
            section="matters", list_query="organization.assignments",
            effect=EffectClass.OWNER_DOMAIN, change="create",
            touches=frozenset(),
        ),
    ]


def query_specs(service: Callable[[], OrganizationService]) -> list[QuerySpec]:
    """本线四条领域查询：席位、目标、制度与交办。"""

    async def list_seats(scope: Scope, params: BaseModel) -> dict[str, Any]:
        """列全部席位（含待补人标记）。"""
        states = await service().list_seat_states(scope)
        return {"seats": [seat_view(s) for s in states]}

    async def list_goals(scope: Scope, params: BaseModel) -> dict[str, Any]:
        """列生效中的组织目标（可按成员绑定筛）。"""
        assert isinstance(params, GoalsQueryParams)
        if params.member_binding_id is not None:
            goals = await service().goals_for_member(scope, BindingId(params.member_binding_id))
        else:
            goals = await service().active_goals(scope)
        return {"goals": [goal_view(g) for g in goals]}

    async def list_rules(scope: Scope, params: BaseModel) -> dict[str, Any]:
        """列组织制度与外部事件订阅。"""
        rules = await service().list_rules(scope)
        subs = await service().list_subscriptions(scope)
        return {
            "rules": [rule_view(r) for r in rules],
            "subscriptions": [subscription_view(s) for s in subs],
        }

    async def list_assignments(scope: Scope, params: BaseModel) -> dict[str, Any]:
        """列派到席位的交办。"""
        assert isinstance(params, AssignmentsQueryParams)
        seat_id = None if params.seat_id is None else SeatId(params.seat_id)
        records = await service().assignment_records(scope, seat_id=seat_id)
        return {"assignments": [assignment_view(r.assignment, r) for r in records]}

    return [
        QuerySpec("organization.seats", EmptyParams, list_seats),
        QuerySpec("organization.goals", GoalsQueryParams, list_goals),
        QuerySpec("organization.rules", EmptyParams, list_rules),
        QuerySpec("organization.assignments", AssignmentsQueryParams, list_assignments),
    ]


__all__ = [
    "AssignmentsQueryParams",
    "CreateOrgInput",
    "DispatchSeatInput",
    "EmptyParams",
    "GoalsQueryParams",
    "HandoverSeatInput",
    "OrganizationCommands",
    "RetireGoalInput",
    "SetGoalInput",
    "SubscribeEventInput",
    "UpsertRuleInput",
    "UpsertSeatInput",
    "assignment_view",
    "command_specs",
    "goal_view",
    "query_specs",
    "rule_view",
    "seat_view",
    "subscription_view",
]
