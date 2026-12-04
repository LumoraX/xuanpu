"""长期授权的 HTTP 接口（契约稿第 13.1 节）：``/v2/grants*`` 六条。

段 ``v2.grants`` 不生效（或本线命令没登记）时交回空路由，由 ``/v2`` 的兜底一律 404。路由只做翻译：
列表与详情走查询，确认、延期、收回以主人本人的作用域经命令总线派对应命令，不另写逻辑；错误由应用的
错误处理器按错误信封转成 404、409、403、400。
"""

from __future__ import annotations

from datetime import date  # noqa: TC003 —— pydantic 运行时要解析注解
from typing import TYPE_CHECKING, Annotated, Any, Literal, cast

from fastapi import APIRouter, Query
from pydantic import BaseModel, ConfigDict

from server.api.v2._v2 import v2_active
from server.api.v2.forms import ScopeDep, result_json
from server.kernel.commands import CommandBus

if TYPE_CHECKING:
    from server.composition import Composer

__all__ = ["router"]


class ExtendBody(BaseModel):
    """延期的请求体：新的到期日（主人本地日期）。"""

    model_config = ConfigDict(extra="forbid")

    until: date


def router(composer: Composer) -> APIRouter:
    """长期授权的六条接口；段关着交回空路由。"""
    api = APIRouter()
    if not v2_active(composer, "grants") or "grants.list" not in composer.queries():
        return api

    def bus() -> CommandBus:
        """组合根里的命令总线。"""
        return cast("CommandBus", composer.port(CommandBus))

    @api.get("/grants")
    async def listing(scope: ScopeDep, state: Annotated[
            Literal["active", "proposed", "all"], Query()] = "all") -> dict[str, Any]:
        """按状态列授权。"""
        result = await bus().query(scope, "grants.list", {"state": state})
        return {"grants": result["grants"]}

    @api.get("/grants/{grant_id}")
    async def one(grant_id: str, scope: ScopeDep) -> dict[str, Any]:
        """一条授权；没有或不是自己的 404。"""
        result = await bus().query(scope, "grants.list", {"grant_id": grant_id})
        return cast("dict[str, Any]", result["grants"][0])

    @api.post("/grants/{grant_id}/confirm")
    async def confirm(grant_id: str, scope: ScopeDep) -> dict[str, Any]:
        """主人确认管家复述的卡。"""
        return result_json(await bus().dispatch(scope, "grants.confirm", {"grant_id": grant_id}))

    @api.post("/grants/{grant_id}/extend")
    async def extend(grant_id: str, body: ExtendBody, scope: ScopeDep) -> dict[str, Any]:
        """主人延期。"""
        return result_json(await bus().dispatch(scope, "grants.extend", {
            "grant_id": grant_id, "until": body.until.isoformat()}))

    @api.delete("/grants/{grant_id}")
    async def revoke(grant_id: str, scope: ScopeDep) -> dict[str, Any]:
        """主人收回，立即生效。"""
        return result_json(await bus().dispatch(scope, "grants.revoke", {"grant_id": grant_id}))

    @api.get("/grants/{grant_id}/uses")
    async def uses(grant_id: str, scope: ScopeDep,
                   limit: Annotated[int, Query()] = 50) -> dict[str, Any]:
        """这条授权被用到的记录，新的在前。"""
        result = await bus().query(scope, "grants.uses", {"grant_id": grant_id, "limit": limit})
        return {"uses": result["uses"]}

    return api
