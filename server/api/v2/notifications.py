"""通知接口（L11，W0b 第 9 节）。

- ``GET /v2/notifications?after=&limit=&unread=``：通知列表（查询 ``notify.list``），
  另带 ``settings``、``remaining_today``、``email_available``；
- ``GET /v2/notifications/settings``：设置与可用性（查询 ``notify.settings``）；
- ``PUT /v2/notifications/settings``：改设置（命令 ``notify.update_settings``），返回同样的形状加
  ``undo``。

写只经命令总线，权限、闸门、留痕在它的 ``dispatch`` 里做一次；这里只做翻译。

第二版推送（N6）生效时（组合根里有 ``PushHandle``）：设置的形状多 ``push_enabled``、``push_available``、
``push_devices`` 三个键，``PUT`` 多收 ``push_enabled``；不生效时与第一版逐字相同。
"""

from __future__ import annotations

import dataclasses
from typing import TYPE_CHECKING, Annotated, Any, cast

from fastapi import APIRouter, Depends, Query, Request
from fastapi.encoders import jsonable_encoder
from pydantic import ConfigDict, ValidationError

from server.api.v2.deps import require_scope
from server.kernel.commands import CommandBus
from server.kernel.errors import PlatformError
from server.kernel.notify.forms import UpdateSettingsInput, UpdateSettingsInputV2
from server.kernel.notify.push.service import PushHandle
from server.kernel.scope import Scope

if TYPE_CHECKING:
    from server.composition import Composer

__all__ = ["router"]

ScopeDep = Annotated[Scope, Depends(require_scope)]


class _RefusedError(PlatformError):
    """请求被拒：带指定的状态码与错误码，由应用统一成响应体。"""

    def __init__(self, status: int, code: str, message: str) -> None:
        """记录状态码、错误码与对主人说的一句话。"""
        super().__init__(message)
        self.status = status
        self.code = code


class SettingsBody(UpdateSettingsInput):
    """``PUT /v2/notifications/settings`` 的请求体；多余字段不收，给了哪项改哪项。"""

    model_config = ConfigDict(extra="forbid")


class SettingsBodyV2(UpdateSettingsInputV2):
    """推送生效时的请求体：多收 ``push_enabled``。"""

    model_config = ConfigDict(extra="forbid")


async def _parse(request: Request, model: type[UpdateSettingsInput]) -> UpdateSettingsInput:
    """读 JSON 请求体并校验；不合法 422 ``invalid_settings``。"""
    try:
        return model.model_validate(await request.json())
    except (ValueError, ValidationError) as exc:
        raise _RefusedError(422, "invalid_settings", "通知设置不合法") from exc


def router(composer: Composer) -> APIRouter:
    """通知的三条接口。"""
    api = APIRouter()
    body_model: type[UpdateSettingsInput] = (
        SettingsBodyV2 if PushHandle in composer.ports() else SettingsBody)

    def bus() -> CommandBus:
        """组合根里的命令总线。"""
        return cast("CommandBus", composer.port(CommandBus))

    @api.get("/notifications")
    async def list_notifications(
            scope: ScopeDep, after: str | None = None,
            limit: Annotated[int, Query(ge=1, le=200)] = 50,
            unread: bool | None = None) -> dict[str, Any]:
        """通知列表，新的在前；带设置、今天还剩几次、能不能发邮件。"""
        params: dict[str, Any] = {"limit": limit}
        if after is not None:
            params["after"] = after
        if unread is not None:
            params["unread"] = unread
        page = await bus().query(scope, "notify.list", params)
        view = await bus().query(scope, "notify.settings", {})
        return {**page, "settings": view, "remaining_today": view["remaining_today"],
                "email_available": view["email_available"]}

    @api.get("/notifications/settings")
    async def get_settings(scope: ScopeDep) -> Any:
        """设置与可用性。"""
        return await bus().query(scope, "notify.settings", {})

    @api.put("/notifications/settings")
    async def put_settings(request: Request, scope: ScopeDep) -> dict[str, Any]:
        """改设置；不合法 422，没连飞书却要打开 409，什么都没给 422。"""
        body = await _parse(request, body_model)
        result = await bus().dispatch(scope, "notify.update_settings",
                                      body.model_dump(exclude_none=True))
        if not result.ok:
            code = str(result.data.get("error", "command_refused"))
            status = 409 if code == "self_message_unavailable" else 422
            raise _RefusedError(status, code, result.reason or "没办成")
        undo = None if result.undo is None else jsonable_encoder(
            dataclasses.asdict(result.undo))
        return {**result.data, "undo": undo}

    return api
