"""久不回设置的 HTTP 接口（契约稿第 13.1 节）：``GET|PUT /v2/silence/settings``。

段 ``v2.silence`` 不生效（或本线命令没登记）时交回空路由，由 ``/v2`` 的兜底一律 404。读走查询，改以主人
本人的作用域经命令总线派 ``silence.update_settings``；``hours`` 不在 1–168 回 400（错误信封）。
"""

from __future__ import annotations

from typing import TYPE_CHECKING, Any, cast

from fastapi import APIRouter
from pydantic import BaseModel, ConfigDict

from server.api.v2._v2 import v2_active
from server.api.v2.forms import ScopeDep, result_json
from server.kernel.commands import CommandBus
from server.kernel.errors import InvalidRequestError

if TYPE_CHECKING:
    from server.composition import Composer

__all__ = ["router"]

MIN_HOURS, MAX_HOURS = 1, 168


class SettingsBody(BaseModel):
    """改设置的请求体（不填的不改）。"""

    model_config = ConfigDict(extra="forbid")

    enabled: bool | None = None
    hours: int | None = None


def router(composer: Composer) -> APIRouter:
    """久不回设置的两条接口；段关着交回空路由。"""
    api = APIRouter()
    if not v2_active(composer, "silence") or "silence.settings" not in composer.queries():
        return api

    def bus() -> CommandBus:
        """组合根里的命令总线。"""
        return cast("CommandBus", composer.port(CommandBus))

    @api.get("/silence/settings")
    async def read(scope: ScopeDep) -> dict[str, Any]:
        """``{enabled, hours, updated_at}``。"""
        return cast("dict[str, Any]", await bus().query(scope, "silence.settings", {}))

    @api.put("/silence/settings")
    async def update(body: SettingsBody, scope: ScopeDep) -> dict[str, Any]:
        """改开关或时长；结果的 ``data`` 带此刻还在等的件数。"""
        if body.hours is not None and not MIN_HOURS <= body.hours <= MAX_HOURS:
            raise InvalidRequestError(f"hours：要在 {MIN_HOURS}–{MAX_HOURS} 小时之间")
        payload = body.model_dump(exclude_none=True)
        return result_json(await bus().dispatch(scope, "silence.update_settings", payload))

    return api
