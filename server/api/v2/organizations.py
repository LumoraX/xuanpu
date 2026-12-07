"""组织玄圃、席位、目标与交办的 HTTP 接口（W4-0 契约稿第 12.1 节；O2 设计稿第 4 节）。

十条路由与 ``docs/architecture/http-api.md``「组织、席位、目标与交办（O2，``v3.organization``）」
逐路径对齐；段 ``v3.organization`` 未生效或组织命令未登记时交回空 ``APIRouter()``，由 ``/v2`` 兜底 404。
"""

from __future__ import annotations

from datetime import date, datetime  # noqa: TC003 —— pydantic 运行时解析注解
from typing import TYPE_CHECKING, Annotated, Any, cast

from fastapi import APIRouter, Query
from pydantic import BaseModel, ConfigDict, Field

from server.api.v2._v3 import v3_active
from server.api.v2.forms import ScopeDep, result_json
from server.contexts.organization.api import (
    SeatHolderKind,  # noqa: TC001 —— pydantic 运行时解析注解
)
from server.kernel.commands import CommandBus
from server.kernel.scope import OrgAdminVerifier, OwnerId

if TYPE_CHECKING:
    from collections.abc import Callable

    from server.composition import Composer

__all__ = ["router"]

_FORBID = ConfigDict(extra="forbid")


class CreateOrganizationBody(BaseModel):
    """``POST /v2/organizations`` 请求体。"""

    model_config = _FORBID

    display_name: str = Field(min_length=1, max_length=200)
    locale: str = "zh-CN"
    timezone: str = "Asia/Shanghai"


class UpsertSeatBody(BaseModel):
    """``POST /v2/organizations/seats`` 请求体。"""

    model_config = _FORBID

    seat_id: str | None = None
    name: str = Field(min_length=1, max_length=200)
    responsibility: str = Field("", max_length=200)
    sla_hours: int = Field(24, ge=1, le=720)
    permissions: list[str] | str = ""
    holder_kind: SeatHolderKind
    member_binding_id: str | None = None
    artisan_id: str | None = None
    is_approver: bool = False


class HandoverSeatBody(BaseModel):
    """``POST /v2/organizations/seats/{seat_id}/handover`` 请求体。"""

    model_config = _FORBID

    holder_kind: SeatHolderKind
    member_binding_id: str | None = None
    artisan_id: str | None = None


class SetGoalBody(BaseModel):
    """``POST /v2/organizations/goals`` 请求体。"""

    model_config = _FORBID

    goal_id: str | None = None
    title: str = Field(min_length=1, max_length=120)
    why: str = Field(min_length=1, max_length=300)
    deadline: date
    responsible_seat_id: str = Field(min_length=1, max_length=64)
    criteria: str | None = None
    priority: int = Field(3, ge=1, le=5)


class DispatchAssignmentBody(BaseModel):
    """``POST /v2/organizations/assignments`` 请求体。"""

    model_config = _FORBID

    seat_id: str = Field(min_length=1, max_length=64)
    brief: str = Field(min_length=1, max_length=500)
    commission_id: str | None = None
    due_at: datetime | None = None


def _mount_org_routes(
    api: APIRouter,
    bus: Callable[[], CommandBus],
    admins: Callable[[], OrgAdminVerifier | None],
) -> None:
    """挂载创建与列举组织玄圃路由。"""

    @api.post("/organizations")
    async def create_organization(body: CreateOrganizationBody, scope: ScopeDep) -> dict[str, Any]:
        """个人主人创建一家组织玄圃，自己成为唯一管理员。"""
        return result_json(await bus().dispatch(scope, "organization.create", {
            "display_name": body.display_name,
            "locale": body.locale,
            "timezone": body.timezone,
        }))

    @api.get("/organizations")
    async def list_organizations(scope: ScopeDep) -> dict[str, Any]:
        """列出当前个人主人管理的组织玄圃。"""
        verifier = admins()
        person_id = OwnerId(scope.actor.id) if scope.actor.kind == "owner" else scope.owner_id
        managed = () if verifier is None else await verifier.list_managed(person_id)
        return {
            "organizations": [
                {
                    "org_owner_id": str(item.org_owner_id),
                    "display_name": item.display_name,
                    "binding_id": item.binding_id,
                }
                for item in managed
            ],
        }


def _mount_seat_routes(api: APIRouter, bus: Callable[[], CommandBus]) -> None:
    """挂载席位查询、增改与交接路由。"""

    @api.get("/organizations/seats")
    async def list_seats(scope: ScopeDep) -> dict[str, Any]:
        """组织作用域下查看席位列表。"""
        return cast("dict[str, Any]", await bus().query(scope, "organization.seats", {}))

    @api.post("/organizations/seats")
    async def upsert_seat(body: UpsertSeatBody, scope: ScopeDep) -> dict[str, Any]:
        """组织作用域下新建或更新席位。"""
        perms = ",".join(body.permissions) if isinstance(body.permissions, list) else body.permissions
        return result_json(await bus().dispatch(scope, "organization.upsert_seat", {
            "seat_id": body.seat_id,
            "name": body.name,
            "responsibility": body.responsibility,
            "sla_hours": body.sla_hours,
            "permissions": perms,
            "holder_kind": body.holder_kind,
            "member_binding_id": body.member_binding_id,
            "artisan_id": body.artisan_id,
            "is_approver": body.is_approver,
        }))

    @api.post("/organizations/seats/{seat_id}/handover")
    async def handover_seat(seat_id: str, body: HandoverSeatBody,
                            scope: ScopeDep) -> dict[str, Any]:
        """组织作用域下交接席位负责方（保留历史交办）。"""
        return result_json(await bus().dispatch(scope, "organization.handover_seat", {
            "seat_id": seat_id,
            "holder_kind": body.holder_kind,
            "member_binding_id": body.member_binding_id,
            "artisan_id": body.artisan_id,
        }))


def _mount_goal_routes(api: APIRouter, bus: Callable[[], CommandBus]) -> None:
    """挂载组织目标查询、设置与停用路由。"""

    @api.get("/organizations/goals")
    async def list_goals(scope: ScopeDep, member_binding_id: Annotated[
            str | None, Query()] = None) -> dict[str, Any]:
        """组织作用域下查看生效组织目标列表（可按成员绑定过滤）。"""
        params: dict[str, Any] = {}
        if member_binding_id is not None:
            params["member_binding_id"] = member_binding_id
        return cast("dict[str, Any]", await bus().query(scope, "organization.goals", params))

    @api.post("/organizations/goals")
    async def set_goal(body: SetGoalBody, scope: ScopeDep) -> dict[str, Any]:
        """组织作用域下新建或更新组织目标（同时生效 ≤ 5 条）。"""
        return result_json(await bus().dispatch(scope, "organization.set_goal", {
            "goal_id": body.goal_id,
            "title": body.title,
            "why": body.why,
            "deadline": body.deadline.isoformat(),
            "responsible_seat_id": body.responsible_seat_id,
            "criteria": body.criteria,
            "priority": body.priority,
        }))

    @api.delete("/organizations/goals/{goal_id}")
    async def retire_goal(goal_id: str, scope: ScopeDep) -> dict[str, Any]:
        """组织作用域下停用一条组织目标。"""
        return result_json(await bus().dispatch(scope, "organization.retire_goal", {
            "goal_id": goal_id,
        }))


def _mount_assignment_routes(api: APIRouter, bus: Callable[[], CommandBus]) -> None:
    """挂载席位交办查询与派活路由。"""

    @api.get("/organizations/assignments")
    async def list_assignments(scope: ScopeDep, seat_id: Annotated[
            str | None, Query()] = None) -> dict[str, Any]:
        """组织作用域下查看派到席位的交办列表。"""
        params: dict[str, Any] = {}
        if seat_id is not None:
            params["seat_id"] = seat_id
        return cast("dict[str, Any]", await bus().query(scope, "organization.assignments", params))

    @api.post("/organizations/assignments")
    async def dispatch_assignment(body: DispatchAssignmentBody,
                                  scope: ScopeDep) -> dict[str, Any]:
        """组织作用域下手动派活到指定席位。"""
        return result_json(await bus().dispatch(scope, "organization.dispatch_seat", {
            "seat_id": body.seat_id,
            "brief": body.brief,
            "commission_id": body.commission_id,
            "due_at": None if body.due_at is None else body.due_at.isoformat(),
        }))


def router(composer: Composer) -> APIRouter:
    """第三版组织玄圃的十条路由；段关着或命令未登记时交回空路由。"""
    api = APIRouter()
    if not v3_active(composer, "organization") or "organization.create" not in composer.commands():
        return api

    def bus() -> CommandBus:
        """取组合根里的命令总线。"""
        return cast("CommandBus", composer.port(CommandBus))

    def admins() -> OrgAdminVerifier | None:
        """取组合根里的组织管理员核验端口。"""
        return cast("OrgAdminVerifier | None", composer.ports().get(OrgAdminVerifier))

    _mount_org_routes(api, bus, admins)
    _mount_seat_routes(api, bus)
    _mount_goal_routes(api, bus)
    _mount_assignment_routes(api, bus)
    return api
