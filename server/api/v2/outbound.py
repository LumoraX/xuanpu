"""对外的 HTTP 接口（N1 稿第 4 节，契约稿第 13.1 节）：拟稿、收到的邀请、已发记录。

| 方法与路径 | 做什么 |
| --- | --- |
| ``GET /v2/outbound/drafts?state=&limit=`` | 查询 ``outbound.drafts``：``{drafts: [DraftView]}`` |
| ``GET /v2/outbound/drafts/{id}`` | 按号读一份 ``DraftView``；没有或别的主人的 404 ``draft_not_found`` |
| ``PUT /v2/outbound/drafts/{id}`` | ``{expected_version, to?, cc?, subject?, body?}`` → 命令 ``outbound.edit_draft`` |
| ``GET /v2/outbound/invitations?state=`` | 查询 ``outbound.invitations``：``{invitations: [InvitationView]}`` |
| ``GET /v2/outbound/sent?limit=`` | 查询 ``outbound.sent``：``{sent: [SentView]}``（只读，没有撤回入口） |

路由只做翻译：改东西经命令总线 ``dispatch``，列表经 ``query``，单份拟稿经 ``OutboundApi``（只读）。
错误用第一版的错误信封：``NotFoundError`` 404、``ConflictError`` 409（版本不符、已发、已丢是
``draft_conflict``）、``InvalidRequestError`` 400。第二版的对外段不生效时交回空路由，由 ``/v2`` 的兜底
一律 404。视图里没有地址。
"""

from __future__ import annotations

from typing import TYPE_CHECKING, Annotated, Any, cast

from fastapi import APIRouter, Query
from pydantic import BaseModel, ConfigDict, Field

from server.api.v2._v2 import v2_active
from server.api.v2.forms import ScopeDep, result_json
from server.contexts.outbound.api import DraftNotFound, OutboundApi, draft_view
from server.kernel.commands import CommandBus

if TYPE_CHECKING:
    from server.composition import Composer

__all__ = ["router"]

SEGMENT = "outbound"
"""第二版的段名。"""


class EditBody(BaseModel):
    """``PUT /v2/outbound/drafts/{id}`` 的请求体；多出的键、类型不对一律 400。"""

    model_config = ConfigDict(extra="forbid")

    expected_version: int = Field(ge=1)
    to: list[str] | None = None
    cc: list[str] | None = None
    subject: str | None = None
    body: str | None = None


def router(composer: Composer) -> APIRouter:
    """对外的五条接口；段不生效时是空路由。"""
    api = APIRouter()
    if not v2_active(composer, SEGMENT):
        return api

    def bus() -> CommandBus:
        """组合根里的命令总线。"""
        return cast("CommandBus", composer.port(CommandBus))

    @api.get("/outbound/drafts")
    async def drafts(scope: ScopeDep, state: Annotated[str, Query()] = "all",
                     limit: Annotated[int, Query()] = 50) -> dict[str, Any]:
        """拟稿列表，新建的在前；``state`` 不认识 400。"""
        result = await bus().query(scope, "outbound.drafts", {"state": state, "limit": limit})
        return {"drafts": result["drafts"]}

    @api.get("/outbound/drafts/{draft_id}")
    async def draft(draft_id: str, scope: ScopeDep) -> dict[str, Any]:
        """一份拟稿；没有或不是自己的 404。"""
        found = await cast("OutboundApi", composer.port(OutboundApi)).draft(scope, draft_id)
        if found is None:
            raise DraftNotFound(f"没有拟稿 {draft_id}")
        return draft_view(found)

    @api.put("/outbound/drafts/{draft_id}")
    async def edit(draft_id: str, body: EditBody, scope: ScopeDep) -> dict[str, Any]:
        """改稿：经命令 ``outbound.edit_draft``；版本不符、已发、已丢 409。

        只转交请求里给了的键：显式给 ``null`` 是清空（主题能清，正文、收件人清不了由命令拒），
        没给的键不动。
        """
        payload = {"draft_id": draft_id, **body.model_dump(exclude_unset=True)}
        return result_json(await bus().dispatch(scope, "outbound.edit_draft", payload))

    @api.get("/outbound/invitations")
    async def invitations(scope: ScopeDep,
                          state: Annotated[str, Query()] = "all") -> dict[str, Any]:
        """收到的邀请，开始早的在前（距上次读主日历超过几分钟先读一次）。"""
        result = await bus().query(scope, "outbound.invitations", {"state": state})
        return {"invitations": result["invitations"]}

    @api.get("/outbound/sent")
    async def sent(scope: ScopeDep, limit: Annotated[int, Query()] = 50) -> dict[str, Any]:
        """已发出的记录，新的在前；只读。"""
        result = await bus().query(scope, "outbound.sent", {"limit": limit})
        return {"sent": result["sent"]}

    return api
