"""互联的 HTTP 接口（O1，W4-0 契约稿第 12.1 节）：``/v2/federation/*`` 六条。

段 ``v3.federation`` 不生效时交回空路由，由 ``/v2`` 的兜底一律 404。
- ``POST /v2/federation/inbox`` 走纯 Ed25519 公钥验签，**不读会话 Cookie**；
- ``GET /v2/federation/identity`` 公开本玄圃 ``PeerNode``（支持 ``?owner_id=`` 供对端核对公钥）；
- 邀请签发、接受、绑定列表与退出全部走命令总线与查询，共享权限、闸门与留痕。
"""

from __future__ import annotations

import json
from typing import TYPE_CHECKING, Annotated, Any, Literal, cast

from fastapi import APIRouter, Body, Query, Request
from pydantic import BaseModel, ConfigDict, Field

from server.api.v2._v3 import v3_active
from server.api.v2.deps import require_scope
from server.api.v2.forms import ScopeDep, result_json
from server.kernel.commands import CommandBus
from server.kernel.errors import InvalidRequestError, NotFoundError
from server.kernel.federation import wire
from server.kernel.federation.identity_service import VaultFederationIdentity
from server.kernel.federation.inbox import VerifiedInbox
from server.kernel.federation.ports import FederationIdentity, FederationInbox
from server.kernel.scope import OwnerId

if TYPE_CHECKING:
    from server.composition import Composer

__all__ = ["router"]

_MAX_INBOX_BYTES = 1024 * 1024
"""单封入站互联信封最大 1 MiB。"""


class IssueInviteBody(BaseModel):
    """签发邀请的请求体。"""

    model_config = ConfigDict(extra="forbid")

    ttl_hours: int | None = Field(default=None, ge=1, le=720)
    max_uses: int = Field(default=1, ge=1, le=20)


class AcceptInviteBody(BaseModel):
    """接受邀请的请求体：支持传邀请 JSON 对象或字符串。"""

    model_config = ConfigDict(extra="forbid")

    invite: dict[str, Any] | None = None
    invite_json: str | None = Field(default=None, min_length=2, max_length=16000)


class LeaveBindingBody(BaseModel):
    """退出绑定的请求体。"""

    model_config = ConfigDict(extra="forbid")

    reason: str = Field(default="", max_length=200)


def _invite_json_from_body(body: AcceptInviteBody) -> str:
    """将请求体规范成 ``federation.accept_invite`` 命令要的 ``invite_json`` 文本。"""
    if (body.invite is None) == (body.invite_json is None):
        raise InvalidRequestError("invite 与 invite_json 必须恰好提供一个")
    if body.invite_json is not None:
        return body.invite_json
    return json.dumps(body.invite, ensure_ascii=False)


def _invite_payload_from_body(body: IssueInviteBody | None) -> dict[str, Any]:
    """整理签发邀请的命令入参。"""
    if body is None:
        return {}
    payload: dict[str, Any] = {"max_uses": body.max_uses}
    if body.ttl_hours is not None:
        payload["ttl_hours"] = body.ttl_hours
    return payload


async def _lookup_identity(
    ident: FederationIdentity, request: Request, owner_id: str | None,
) -> dict[str, Any]:
    """按 ``?owner_id=`` 只读查公开身份，或按当前登录作用域取/建本玄圃身份。"""
    if owner_id is not None:
        cleaned = owner_id.strip()
        if not cleaned:
            raise InvalidRequestError("owner_id 不能为空")
        if isinstance(ident, VaultFederationIdentity):
            peer = await ident.get_public_identity(OwnerId(cleaned))
            if peer is not None:
                return wire.peer_to_wire(peer)
        raise NotFoundError("未找到该玄圃的公开互联身份")
    scope = await require_scope(request)
    return wire.peer_to_wire(await ident.ensure_identity(scope))


async def _deliver_inbox_bytes(inbox: FederationInbox, raw: bytes) -> str:
    """将入站原始 JSON 字节交给收件箱验签受理。"""
    if not raw:
        raise InvalidRequestError("信封请求体不能为空")
    if len(raw) > _MAX_INBOX_BYTES:
        raise InvalidRequestError("互联信封超过大小上限")
    if isinstance(inbox, VerifiedInbox):
        return await inbox.receive_raw(raw)
    try:
        parsed = json.loads(raw.decode("utf-8"))
        envelope = wire.envelope_from_wire(parsed)
    except (UnicodeDecodeError, json.JSONDecodeError, KeyError, ValueError, TypeError) as exc:
        raise InvalidRequestError(f"互联信封格式不合法：{exc}") from exc
    return await inbox.receive(envelope)


def router(composer: Composer) -> APIRouter:
    """互联的六条 HTTP 接口；段关着时交回空路由。"""
    api = APIRouter()
    if not v3_active(composer, "federation"):
        return api

    def bus() -> CommandBus:
        """组合根里的命令总线。"""
        return cast("CommandBus", composer.port(CommandBus))

    @api.get("/federation/identity")
    async def get_identity(
        request: Request,
        owner_id: Annotated[str | None, Query()] = None,
    ) -> dict[str, Any]:
        """返回本玄圃或指定 ``?owner_id=`` 的公开 ``PeerNode``。"""
        ident = cast("FederationIdentity", composer.port(FederationIdentity))
        return await _lookup_identity(ident, request, owner_id)

    @api.post("/federation/inbox", status_code=202)
    async def post_inbox(request: Request) -> dict[str, Any]:
        """接收签名 ``FederationEnvelope``（纯公钥验签，不读会话 Cookie）。"""
        inbox = cast("FederationInbox", composer.port(FederationInbox))
        envelope_id = await _deliver_inbox_bytes(inbox, await request.body())
        return {"accepted": True, "envelope_id": envelope_id}

    @api.post("/federation/invites")
    async def issue_invite(
        scope: ScopeDep,
        body: Annotated[IssueInviteBody | None, Body()] = None,
    ) -> dict[str, Any]:
        """组织管理员签发成员邀请。"""
        return result_json(
            await bus().dispatch(scope, "federation.issue_invite", _invite_payload_from_body(body)),
        )

    @api.post("/federation/invites/accept")
    async def accept_invite(body: AcceptInviteBody, scope: ScopeDep) -> dict[str, Any]:
        """个人主人校验并接受组织邀请。"""
        payload = {"invite_json": _invite_json_from_body(body)}
        return result_json(await bus().dispatch(scope, "federation.accept_invite", payload))

    @api.get("/federation/bindings")
    async def list_bindings(
        scope: ScopeDep,
        state: Annotated[Literal["active", "exited", "all"], Query()] = "active",
    ) -> dict[str, Any]:
        """查看本主人的互联绑定列表。"""
        result = await bus().query(scope, "federation.bindings", {"state": state})
        return {"bindings": result["bindings"]}

    @api.post("/federation/bindings/{binding_id}/leave")
    async def leave_binding(
        binding_id: str,
        scope: ScopeDep,
        body: Annotated[LeaveBindingBody | None, Body()] = None,
    ) -> dict[str, Any]:
        """退出一条互联绑定。"""
        reason = body.reason if body is not None else ""
        return result_json(
            await bus().dispatch(
                scope, "federation.leave", {"binding_id": binding_id, "reason": reason},
            ),
        )

    return api
