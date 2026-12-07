"""纠偏学习的 HTTP 接口（W4-0 契约稿第 12.1 节、E2 设计稿第 4 节）：``GET /v2/learning/insights``。

段 ``v3.learning`` 不生效（或查询 ``learning.insights`` 未登记）时交回空路由，由 ``/v2`` 兜底一律 404。
"""

from __future__ import annotations

from typing import TYPE_CHECKING, Any, cast

from fastapi import APIRouter

from server.api.v2._v3 import v3_active
from server.api.v2.forms import ScopeDep  # noqa: TC001 —— FastAPI 运行时要解析依赖
from server.kernel.commands import CommandBus

if TYPE_CHECKING:
    from server.composition import Composer

__all__ = ["router"]


def router(composer: Composer) -> APIRouter:
    """纠偏学习洞察接口；段关着交回空路由。"""
    api = APIRouter()
    if not v3_active(composer, "learning") or "learning.insights" not in composer.queries():
        return api

    def bus() -> CommandBus:
        """组合根里的命令总线。"""
        return cast("CommandBus", composer.port(CommandBus))

    @api.get("/learning/insights")
    async def learning_insights(
        scope: ScopeDep,
        include_single_fixes: bool = False,
    ) -> dict[str, Any]:
        """返回 ``{learned_corrections: [...], counts: {...}}``。"""
        return cast(
            "dict[str, Any]",
            await bus().query(
                scope, "learning.insights", {"include_single_fixes": include_single_fixes},
            ),
        )

    return api
