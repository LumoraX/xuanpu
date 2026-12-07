"""隔间与成员视角的 HTTP 接口（O3，W4-0 契约稿第 12.1 节）：``/v2/compartments*`` 三条。

段 ``v3.compartments`` 不生效（或查询/命令未登记）时交回空路由，由 ``/v2`` 兜底回 404。
全部路由严格对应 ``docs/architecture/http-api.md`` 预登记的路径：
- ``GET /v2/compartments``
- ``POST /v2/compartments/{realm_id}/exit``
- ``GET /v2/compartments/{realm_id}/goals``
"""

from __future__ import annotations

from typing import TYPE_CHECKING, Annotated, Any, cast

from fastapi import APIRouter, Body, Query
from pydantic import BaseModel, ConfigDict

from server.api.v2._v3 import v3_active
from server.api.v2.forms import ScopeDep, result_json
from server.kernel.commands import CommandBus

if TYPE_CHECKING:
    from server.composition import Composer

__all__ = ["router"]


class ExitBody(BaseModel):
    """退出隔间的可选请求体；缺省同时清理工作缓存。"""

    model_config = ConfigDict(extra="forbid")

    purge_cache: bool = True


def router(composer: Composer) -> APIRouter:
    """隔间的三条 HTTP 接口；段关着时交回空路由。"""
    api = APIRouter()
    if not v3_active(composer, "compartments") or "compartments.list" not in composer.queries():
        return api

    def bus() -> CommandBus:
        """组合根里的命令总线。"""
        return cast("CommandBus", composer.port(CommandBus))

    @api.get("/compartments")
    async def list_compartments(
        scope: ScopeDep,
        include_exited: Annotated[bool, Query()] = False,
    ) -> dict[str, Any]:
        """列出个人主人的隔间（含私人隔间概况与已加入的组织/外部企业账号隔间）。"""
        result = await bus().query(
            scope, "compartments.list", {"include_exited": include_exited}
        )
        return {
            "private": {"compartment": "private", "state": "active"},
            "compartments": result["compartments"],
        }

    @api.post("/compartments/{realm_id}/exit")
    async def exit_compartment(
        realm_id: str,
        scope: ScopeDep,
        body: Annotated[ExitBody | None, Body()] = None,
    ) -> dict[str, Any]:
        """退出指定组织隔间并清理工作缓存（保留本人笔记）。"""
        purge = True if body is None else body.purge_cache
        return result_json(
            await bus().dispatch(
                scope,
                "compartments.exit",
                {"realm_id": realm_id, "purge_cache": purge},
            )
        )

    @api.get("/compartments/{realm_id}/goals")
    async def compartment_goals(realm_id: str, scope: ScopeDep) -> dict[str, Any]:
        """查看该组织隔间内与本人所坐席位相关的组织目标。"""
        result = await bus().query(scope, "compartments.org_goals", {"realm_id": realm_id})
        return {"realm_id": realm_id, "goals": result["goals"]}

    return api
