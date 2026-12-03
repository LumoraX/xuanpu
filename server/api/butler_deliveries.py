"""个人资料的后台整理、状态和产物空间。"""

from __future__ import annotations

from typing import TYPE_CHECKING, Annotated, Any

from fastapi import APIRouter, Depends, Query
from pydantic import BaseModel, ConfigDict, Field

from server.api.auth import Caller  # noqa: TC001 —— FastAPI 运行时解析
from server.api.legacy_entry import closed_to_owners
from server.contexts.agenda.api import (  # noqa: TC001 —— FastAPI 运行时解析
    DeliveryId,
    DeliveryRequest,
)
from server.kernel.errors import InvalidRequestError

if TYPE_CHECKING:
    from server.platform import Platform

_PATH = "/v1/workspace/butler-deliveries"


class ButlerOrganizationBody(BaseModel):
    """开启或关闭一个文件的保存后自动整理。"""

    model_config = ConfigDict(extra="forbid", strict=True)
    version: int = Field(ge=1)
    enabled: bool


def butler_deliveries_router(platform: Platform) -> APIRouter:
    """登记、回看、取消和重试本人作业，沿用工作台身份与 CSRF。

    后台整理由旧管家执行，与旧管家的其他入口一样对第一版的主人隐藏（``closed_to_owners``）。
    """
    router = APIRouter(dependencies=[Depends(closed_to_owners)])

    @router.post(_PATH)
    async def create(body: DeliveryRequest, who: Caller) -> dict[str, Any]:
        """保存处理意图，后台只读取已授权和固定的材料。"""
        if body.retry_of is not None:
            raise InvalidRequestError("请通过作业的重试入口提交")
        if body.request_id.startswith(("auto-", "retry-")):
            raise InvalidRequestError("请使用新的手动整理请求标识")
        return await platform.butler.delivery_jobs.start(who, body)

    @router.put("/v1/workspace/files/{file_id}/butler-organization")
    async def set_automatic(file_id: DeliveryId, body: ButlerOrganizationBody, who: Caller) -> dict[str, Any]:
        """按当前文件版本更新保存后的处理策略。"""
        return await platform.workspace.butler_deliveries.set_automatic(
            who, file_id, version=body.version, enabled=body.enabled,
        )

    @router.get(_PATH)
    async def index(
        who: Caller, file_id: DeliveryId | None = None,
        revision: Annotated[int | None, Query(ge=0, le=1000)] = None,
        message_id: Annotated[int | None, Query(ge=1, lt=9223372036854775807)] = None,
        limit: Annotated[int, Query(ge=1, le=100)] = 40,
        before_at: Annotated[float | None, Query(ge=0, lt=float("inf"))] = None,
        before_id: DeliveryId | None = None,
    ) -> dict[str, Any]:
        """按本人及明确来源返回作业状态，支持稳定分页。"""
        if (revision is not None and file_id is None) or (message_id is not None and file_id is not None):
            raise InvalidRequestError("请指定一类完整的整理来源")
        if (before_at is None) != (before_id is None):
            raise InvalidRequestError("分页位置需要时间和作业标识")
        source: dict[str, Any] = {}
        if message_id is not None:
            source["message_id"] = message_id
        if file_id is not None:
            source["file_id"] = file_id
        if revision is not None:
            source["revision"] = revision
        before = (before_at, before_id) if before_at is not None and before_id is not None else None
        found = await platform.workspace.butler_deliveries.list(who, source=source or None, limit=limit + 1, before=before)
        next_before = None
        if len(found) > limit:
            tail = found[limit - 1]
            next_before = {"before_at": tail["created_at"], "before_id": tail["id"]}
        return {"items": found[:limit], "next": next_before}

    @router.get(_PATH + "/{delivery_id}")
    async def get(delivery_id: DeliveryId, who: Caller) -> dict[str, Any]:
        """定位本人处于任意状态的一个作业。"""
        return await platform.workspace.butler_deliveries.get(who, delivery_id)

    @router.post(_PATH + "/{delivery_id}/cancel")
    async def cancel(delivery_id: DeliveryId, who: Caller) -> dict[str, Any]:
        """停止尚未完成的作业并使迟来的模型结果失效。"""
        return await platform.butler.delivery_jobs.cancel(who, delivery_id)

    @router.post(_PATH + "/{delivery_id}/retry")
    async def retry(delivery_id: DeliveryId, who: Caller) -> dict[str, Any]:
        """用相同来源发起可去重的重试。"""
        return await platform.butler.delivery_jobs.retry(who, delivery_id)

    return router
