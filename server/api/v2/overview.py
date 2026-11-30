"""``GET /v2/overview``（概览）与 ``GET /v2/stage``（舞台）：经命令总线的查询（L3 规范第 8 节）。"""

from __future__ import annotations

from typing import TYPE_CHECKING, Annotated, Any, cast

from fastapi import APIRouter, Depends
from fastapi.encoders import jsonable_encoder

from server.api.v2.deps import require_scope
from server.api.v2.stream import cursor_param
from server.kernel.commands import CommandBus
from server.kernel.scope import Scope

if TYPE_CHECKING:
    from server.composition import Composer

__all__ = ["router"]

ScopeDep = Annotated[Scope, Depends(require_scope)]


def router(composer: Composer) -> APIRouter:
    """概览与舞台两条接口。"""
    api = APIRouter()

    def bus() -> CommandBus:
        """组合根里的命令总线（每次请求现取）。"""
        return cast("CommandBus", composer.port(CommandBus))

    @api.get("/overview")
    async def overview(scope: ScopeDep) -> Any:
        """今天的概览：在办、等主人、已办、通知。"""
        return jsonable_encoder(await bus().query(scope, "experience.overview", {}))

    @api.get("/stage")
    async def stage(scope: ScopeDep, after_seq: str | None = None) -> Any:
        """舞台事件：``{"events": [...], "last_seq": n}``；游标不合法 400。

        不带 ``after_seq``（或给空串）时查询参数里也不带，舞台给最近 ``stage_recent`` 条；
        带了就校验后原样传下去，给其后的全部。
        """
        params: dict[str, int] = {}
        if after_seq is not None and after_seq != "":
            params["after_seq"] = cursor_param(after_seq, "after_seq")
        return jsonable_encoder(await bus().query(scope, "experience.stage", params))

    return api
