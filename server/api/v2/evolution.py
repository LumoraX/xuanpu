"""进化流水线与脱敏分享的 HTTP 接口（W4-0 契约稿第 12.1 节）：``/v2/evolution/*``。

段 ``v3.evolution`` 不生效（或本线查询未登记）时交回空路由，由 ``/v2`` 兜底一律 404。
路由只做翻译：查询走 ``CommandBus.query``，批准/拒绝/确认分享经 ``CommandBus.dispatch`` 过闸并核验
``owner_actor``，脱敏预览调只读入口 ``EvolutionApi.preview_share``。
"""

from __future__ import annotations

from typing import TYPE_CHECKING, Annotated, Any, Literal, cast

from fastapi import APIRouter, Query
from pydantic import BaseModel, ConfigDict, Field

from server.api.v2._v3 import v3_active
from server.api.v2.forms import ScopeDep, result_json
from server.contexts.evolution.api import EvolutionApi
from server.contexts.evolution.v3.forms import preview_json
from server.kernel.commands import CommandBus

if TYPE_CHECKING:
    from server.composition import Composer

__all__ = ["router"]


class SharePreviewBody(BaseModel):
    """生成脱敏分享预览的请求体。"""

    model_config = ConfigDict(extra="forbid")

    message_ids: list[str] = Field(min_length=1, max_length=200)


class ShareConfirmBody(BaseModel):
    """主人确认分享脱敏预览的请求体。"""

    model_config = ConfigDict(extra="forbid")

    preview_id: str = Field(min_length=1, max_length=64)


def router(composer: Composer) -> APIRouter:
    """进化流水线的 ``/v2/evolution/*`` 接口；段关着时交回空路由。"""
    api = APIRouter()
    if not v3_active(composer, "evolution") or "evolution.proposals" not in composer.queries():
        return api

    def bus() -> CommandBus:
        """组合根里的命令总线。"""
        return cast("CommandBus", composer.port(CommandBus))

    def evo() -> EvolutionApi:
        """组合根里的进化服务端口。"""
        return cast("EvolutionApi", composer.port(EvolutionApi))

    @api.get("/evolution/proposals")
    async def list_proposals(
        scope: ScopeDep,
        state: Annotated[
            Literal["all", "pending_owner", "approved", "rejected", "rolled_back"], Query()
        ] = "all",
    ) -> dict[str, Any]:
        """查看管家提议的新本事（技能/匠人）列表。"""
        result = await bus().query(scope, "evolution.proposals", {"state": state})
        return {"proposals": result["proposals"]}

    @api.post("/evolution/proposals/{proposal_id}/approve")
    async def approve_proposal(proposal_id: str, scope: ScopeDep) -> dict[str, Any]:
        """主人本人批准启用提议的新本事。"""
        return result_json(
            await bus().dispatch(scope, "evolution.approve_proposal", {"proposal_id": proposal_id})
        )

    @api.post("/evolution/proposals/{proposal_id}/reject")
    async def reject_proposal(proposal_id: str, scope: ScopeDep) -> dict[str, Any]:
        """主人本人拒绝提议的新本事。"""
        return result_json(
            await bus().dispatch(scope, "evolution.reject_proposal", {"proposal_id": proposal_id})
        )

    @api.post("/evolution/capabilities/{plugin_id}/rollback")
    async def rollback_capability(plugin_id: str, scope: ScopeDep) -> dict[str, Any]:
        """主人本人将自造技能或匠人一键退回上一版（初版无旧版时停用卸载）。"""
        return result_json(
            await bus().dispatch(scope, "evolution.rollback_capability", {"plugin_id": plugin_id})
        )

    @api.post("/evolution/shares/preview")
    async def preview_share(body: SharePreviewBody, scope: ScopeDep) -> dict[str, Any]:
        """对选定对话消息生成确定性脱敏后的分享预览（30 分钟有效，不落原文）。"""
        preview = await evo().preview_share(scope, message_ids=body.message_ids)
        return {"preview": preview_json(preview)}

    @api.post("/evolution/shares/confirm")
    async def confirm_share(body: ShareConfirmBody, scope: ScopeDep) -> dict[str, Any]:
        """主人本人确认将脱敏预览分享为评测轨迹。"""
        return result_json(
            await bus().dispatch(scope, "evolution.share_conversation", {"preview_id": body.preview_id})
        )

    return api
