"""治理的 HTTP 接口：等我定的事、留痕、撤回。

四条接口只经组合根里的 ``CommandBus`` 端口办事（命令走 ``dispatch``、列表走 ``query``），不碰
治理上下文的内部；权限、闸门、留痕都在总线里。找不到或属于别的主人的号由应用的错误处理器转成
404，撤回过期转成 409。
"""

from __future__ import annotations

from typing import TYPE_CHECKING, Annotated, Any, cast

from fastapi import APIRouter, Query
from pydantic import BaseModel, ConfigDict

from server.api.v2.forms import ScopeDep, result_json
from server.kernel.commands import CommandBus

if TYPE_CHECKING:
    from server.composition import Composer

__all__ = ["router"]


class ResolveBody(BaseModel):
    """对待定事项拍板的请求体；缺 ``approved`` 或类型不对一律 400（``invalid_request``）。"""

    model_config = ConfigDict(extra="forbid", strict=True)

    approved: bool


def router(composer: Composer) -> APIRouter:
    """治理的四条接口。"""
    api = APIRouter()

    def bus() -> CommandBus:
        """组合根里的命令总线。"""
        return cast("CommandBus", composer.port(CommandBus))

    @api.get("/decisions")
    async def pending(scope: ScopeDep) -> dict[str, Any]:
        """还在等主人定的事。"""
        result = await bus().query(scope, "governance.pending_decisions", {})
        return {"decisions": result["decisions"]}

    @api.post("/decisions/{decision_id}")
    async def resolve(decision_id: str, body: ResolveBody, scope: ScopeDep) -> dict[str, Any]:
        """对一件待定拍板；没有或不是自己的 404。"""
        return result_json(await bus().dispatch(scope, "governance.resolve_decision", {
            "decision_id": decision_id, "approved": body.approved}))

    @api.get("/records")
    async def records(scope: ScopeDep, after: Annotated[str | None, Query()] = None,
                      limit: Annotated[int, Query()] = 50) -> dict[str, Any]:
        """留痕新的在前翻页；``after`` 不是自己的留痕 404。"""
        params: dict[str, Any] = {"limit": limit}
        if after is not None:
            params["after"] = after
        result = await bus().query(scope, "governance.records", params)
        return {"records": result["records"], "next_after": result["next_after"]}

    @api.post("/undo/{undo_id}")
    async def undo(undo_id: str, scope: ScopeDep) -> dict[str, Any]:
        """撤回一次改动；没有 404，过期 409。"""
        return result_json(await bus().dispatch(scope, "governance.undo",
                                                {"undo_id": undo_id}))

    return api
