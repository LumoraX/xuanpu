"""查证的 HTTP 接口（契约稿第 13.1 节）：``GET /v2/inquiries``、``GET /v2/inquiries/{id}``。

段 ``v2.inquiry`` 不生效（或本线查询没登记）时交回空路由，由 ``/v2`` 的兜底一律 404。两条都经查询
``inquiry.list``；别的主人的、没有的交 404 ``inquiry_not_found``。
"""

from __future__ import annotations

from typing import TYPE_CHECKING, Any, Literal, cast

from fastapi import APIRouter

from server.api.v2._v2 import v2_active
from server.api.v2.forms import ScopeDep  # noqa: TC001 —— FastAPI 运行时要解析依赖
from server.kernel.commands import CommandBus

if TYPE_CHECKING:
    from server.composition import Composer

__all__ = ["router"]


def router(composer: Composer) -> APIRouter:
    """查证的两条接口；段关着交回空路由。"""
    api = APIRouter()
    if not v2_active(composer, "inquiry") or "inquiry.list" not in composer.queries():
        return api

    def bus() -> CommandBus:
        """组合根里的命令总线。"""
        return cast("CommandBus", composer.port(CommandBus))

    @api.get("/inquiries")
    async def list_inquiries(scope: ScopeDep,
                             state: Literal["open", "resolved", "shelved", "all"] = "all",
                             limit: int = 50) -> dict[str, Any]:
        """``{inquiries: [InquiryView]}``，最新开的在前。"""
        params = {"state": state, "limit": limit}
        return cast("dict[str, Any]", await bus().query(scope, "inquiry.list", params))

    @api.get("/inquiries/{inquiry_id}")
    async def one(inquiry_id: str, scope: ScopeDep) -> dict[str, Any]:
        """一件 ``InquiryView``；没有 404 ``inquiry_not_found``。"""
        found = await bus().query(scope, "inquiry.list", {"id": inquiry_id})
        return cast("dict[str, Any]", found["inquiries"][0])

    return api
