"""互联领域命令、查询与声明式表单（O1，W4-0 契约稿第 12.2 节）。

三条命令均归「更多 · 连接」（``connections``），效应 ``OWNER_DOMAIN``，``touches={"federation"}``，
不可撤回（退出走 ``federation.leave``），且在管家拒绝清单（``BUTLER_DENIED_PREFIXES`` 的
``federation.``）内；处理函数另做一层纵深防御，自查 ``owner_actor(allow_org_admin=True)``。
"""

from __future__ import annotations

import json
from dataclasses import replace
from typing import TYPE_CHECKING, Any, Literal, cast

from pydantic import BaseModel, ConfigDict, Field

from server.kernel.commands import CommandContext, CommandResult, CommandSpec, QuerySpec
from server.kernel.errors import InvalidRequestError, PermissionDeniedError
from server.kernel.federation import schemas, wire
from server.kernel.federation.ports import BindingId
from server.kernel.forms import form_from_model
from server.kernel.gate.ports import EffectClass, GateRequest, Origin, Protected
from server.kernel.gate.seal import owner_actor

if TYPE_CHECKING:
    from collections.abc import Callable

    from server.kernel.federation.membership import DocumentMembershipRegistry
    from server.kernel.scope import Scope

_TOUCHES_FEDERATION: frozenset[Protected] = frozenset({"federation"})


def _require_owner_actor(scope: Scope, action: str) -> None:
    """纵深防御：核验执行者确为主人本人或经签发的组织管理员（``owner_actor(allow_org_admin=True)``）。"""
    probe = GateRequest(
        scope=scope,
        effect=EffectClass.OWNER_DOMAIN,
        action=action,
        target=None,
        input_labels=(),
        origin=Origin.OWNER_SAID,
        summary=action,
    )
    if not owner_actor(probe, allow_org_admin=True):
        raise PermissionDeniedError("只有主人本人或组织管理员能执行互联管理命令")


class IssueInviteInput(BaseModel):
    """``federation.issue_invite`` 入参。"""

    model_config = ConfigDict(extra="forbid")

    ttl_hours: int = Field(
        default=72,
        ge=1,
        le=720,
        json_schema_extra={"label": {"zh": "有效时长（小时）", "en": "Valid for (hours)"}},
    )
    max_uses: int = Field(
        default=1,
        ge=1,
        le=20,
        json_schema_extra={"label": {"zh": "最多可用次数", "en": "Max uses"}},
    )


class AcceptInviteInput(BaseModel):
    """``federation.accept_invite`` 入参。"""

    model_config = ConfigDict(extra="forbid")

    invite_json: str = Field(
        min_length=2,
        max_length=16000,
        json_schema_extra={
            "label": {"zh": "组织邀请内容（JSON）", "en": "Organization invite (JSON)"},
            "multiline": True,
        },
    )


class LeaveFederationInput(BaseModel):
    """``federation.leave`` 入参。"""

    model_config = ConfigDict(extra="forbid")

    binding_id: str = Field(
        min_length=1,
        max_length=128,
        json_schema_extra={"label": {"zh": "互联绑定号", "en": "Binding ID"}},
    )
    reason: str = Field(
        default="",
        max_length=200,
        json_schema_extra={"label": {"zh": "退出说明", "en": "Reason"}},
    )


class ListBindingsParams(BaseModel):
    """``federation.bindings`` 查询参数。"""

    model_config = ConfigDict(extra="forbid")

    state: Literal["active", "exited", "all"] = "active"


class ListInvitesParams(BaseModel):
    """``federation.invites`` 查询参数。"""

    model_config = ConfigDict(extra="forbid")

    include_expired: bool = False


class FederationCommands:
    """互联三条命令与两条查询的处理函数集合。"""

    def __init__(self, registry: Callable[[], DocumentMembershipRegistry]) -> None:
        """注入成员绑定登记服务（延迟取用）。"""
        self._registry = registry

    async def issue_invite(
        self, scope: Scope, raw: BaseModel, ctx: CommandContext,
    ) -> CommandResult:
        """签发一份组织入伙邀请。"""
        del ctx
        _require_owner_actor(scope, "federation.issue_invite")
        inp = cast("IssueInviteInput", raw)
        invite = await self._registry().issue_invite(
            scope, ttl_hours=inp.ttl_hours, max_uses=inp.max_uses,
        )
        wire_obj = wire.invite_to_wire(invite)
        return CommandResult(
            ok=True,
            data={
                "invite": wire_obj,
                "invite_json": json.dumps(wire_obj, ensure_ascii=False),
            },
        )

    async def accept_invite(
        self, scope: Scope, raw: BaseModel, ctx: CommandContext,
    ) -> CommandResult:
        """个人主人校验并接受一份组织邀请。"""
        del ctx
        _require_owner_actor(scope, "federation.accept_invite")
        inp = cast("AcceptInviteInput", raw)
        try:
            parsed = json.loads(inp.invite_json)
        except json.JSONDecodeError as exc:
            raise InvalidRequestError(f"邀请内容不是合法 JSON：{exc}") from exc
        if not isinstance(parsed, dict):
            raise InvalidRequestError("邀请内容必须是 JSON 对象")
        schemas.validate_invite_wire(parsed)
        try:
            invite = wire.invite_from_wire(parsed)
        except (KeyError, ValueError, TypeError) as exc:
            raise InvalidRequestError(f"邀请内容字段不合法：{exc}") from exc
        binding = await self._registry().accept_invite(scope, invite)
        return CommandResult(ok=True, data={"binding": wire.binding_to_wire(binding)})

    async def leave(
        self, scope: Scope, raw: BaseModel, ctx: CommandContext,
    ) -> CommandResult:
        """退出一条互联绑定。"""
        del ctx
        _require_owner_actor(scope, "federation.leave")
        inp = cast("LeaveFederationInput", raw)
        left = await self._registry().leave(
            scope, BindingId(inp.binding_id), reason=inp.reason,
        )
        return CommandResult(ok=True, data={"binding": wire.binding_to_wire(left)})

    async def list_bindings(self, scope: Scope, raw: BaseModel) -> dict[str, Any]:
        """列出本主人的互联绑定。"""
        params = cast("ListBindingsParams", raw)
        items = await self._registry().list_bindings(scope, state=params.state)
        return {"bindings": [wire.binding_to_wire(b) for b in items]}

    async def list_invites(self, scope: Scope, raw: BaseModel) -> dict[str, Any]:
        """列出组织签发的邀请。"""
        params = cast("ListInvitesParams", raw)
        items = await self._registry().list_invites(scope, include_expired=params.include_expired)
        return {"invites": items}


def command_specs(commands: FederationCommands) -> tuple[CommandSpec, ...]:
    """三条互联命令定义（双语标题与表单、``touches={"federation"}``、``undoable=False``）。"""
    issue_form = replace(
        form_from_model(IssueInviteInput, section="connections"),
        list_query="federation.invites",
    )
    accept_form = replace(
        form_from_model(AcceptInviteInput, section="connections"),
        list_query="federation.bindings",
    )
    leave_form = replace(
        form_from_model(LeaveFederationInput, section="connections"),
        list_query="federation.bindings",
    )
    return (
        CommandSpec(
            name="federation.issue_invite",
            input_model=IssueInviteInput,
            handler=commands.issue_invite,
            form=issue_form,
            effect=EffectClass.OWNER_DOMAIN,
            title={"zh": "签发组织邀请", "en": "Issue organization invite"},
            change="create",
            touches=_TOUCHES_FEDERATION,
            undoable=False,
        ),
        CommandSpec(
            name="federation.accept_invite",
            input_model=AcceptInviteInput,
            handler=commands.accept_invite,
            form=accept_form,
            effect=EffectClass.OWNER_DOMAIN,
            title={"zh": "接受组织邀请", "en": "Accept organization invite"},
            change="create",
            touches=_TOUCHES_FEDERATION,
            undoable=False,
        ),
        CommandSpec(
            name="federation.leave",
            input_model=LeaveFederationInput,
            handler=commands.leave,
            form=leave_form,
            effect=EffectClass.OWNER_DOMAIN,
            title={"zh": "退出组织互联", "en": "Leave organization federation"},
            change="modify",
            touches=_TOUCHES_FEDERATION,
            undoable=False,
        ),
    )


def query_specs(commands: FederationCommands) -> tuple[QuerySpec, ...]:
    """两条互联查询定义。"""
    return (
        QuerySpec(
            name="federation.bindings",
            params_model=ListBindingsParams,
            handler=commands.list_bindings,
        ),
        QuerySpec(
            name="federation.invites",
            params_model=ListInvitesParams,
            handler=commands.list_invites,
        ),
    )


__all__ = [
    "AcceptInviteInput",
    "FederationCommands",
    "IssueInviteInput",
    "LeaveFederationInput",
    "ListBindingsParams",
    "ListInvitesParams",
    "command_specs",
    "query_specs",
]
