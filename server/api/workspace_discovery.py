"""个人文件的固定链接、最近打开、正文查找及反向引用接口。"""

from __future__ import annotations

from typing import TYPE_CHECKING, Annotated, Any, Literal

from fastapi import APIRouter, Query, Request, Response
from pydantic import Field

from server.api.auth import Caller  # noqa: TC001 — FastAPI 运行时解析
from server.contexts.agenda.workspace.file_discovery import FileDiscovery
from server.contexts.agenda.workspace.input_context import InputContext
from server.contexts.agenda.workspace.models import Identifier, StrictModel
from server.kernel.errors import ConflictError, NotFoundError

if TYPE_CHECKING:
    from server.platform import Platform

_Kind = Literal["file", "person", "organization", "matter", "todo"]


class ContextBody(StrictModel):
    """有界输入片段与对应的活动文件版本。"""

    text: str = Field(min_length=1, max_length=6000)
    file_id: Identifier | None = None
    revision: int | None = Field(default=None, ge=1)


class SearchFileBody(StrictModel):
    """搜索短语通过请求体发送，避免进入访问路径日志。"""

    q: str = Field(min_length=1, max_length=160)
    limit: int = Field(default=20, ge=1, le=50)


class IgnoreContextBody(StrictModel):
    """同一版本内要忽略的候选。"""

    file_id: Identifier
    revision: int = Field(ge=1)
    key: str = Field(pattern=r"^[0-9a-f]{32}$")


def discovery_router(platform: Platform) -> APIRouter:
    """接口统一经过本人作用域与原始对象授权。"""
    router = APIRouter(prefix="/v1/workspace")
    discovery = FileDiscovery(platform.workspace)

    async def memory(who: Caller, text: str) -> list[dict[str, Any]]:
        """候选关联以记忆上下文当前可访问的档案为准。"""
        return await platform.people.resolve_mentions(who, text, include_companies=True)

    context = InputContext(platform.workspace, memory)

    @router.get("/file-locations/{file_id}")
    async def locate(who: Caller, file_id: str, response: Response) -> dict[str, Any]:
        """解析一条本人活动文件链接。"""
        response.headers["Cache-Control"] = "private, no-store"
        return await discovery.location(who, file_id)

    @router.get("/file-search")
    async def recent(
        who: Caller, response: Response,
        limit: Annotated[int, Query(ge=1, le=50)] = 20,
    ) -> dict[str, Any]:
        """提供仍可查看的最近打开记录。"""
        response.headers["Cache-Control"] = "private, no-store"
        return {"items": (await discovery.recent(who))[:limit]}

    @router.post("/file-search")
    async def search(who: Caller, request: Request, response: Response, body: SearchFileBody) -> dict[str, Any]:
        """返回标题与最新正文的命中位置及片段。"""
        response.headers["Cache-Control"] = "private, no-store"
        return {"items": await discovery.search(who, body.q, body.limit, disconnected=request.is_disconnected)}

    @router.post("/file-locations/{file_id}/opened", status_code=204)
    async def opened(who: Caller, file_id: str) -> Response:
        """记录实际打开的活动文件。"""
        await discovery.remember(who, file_id)
        return Response(status_code=204)

    @router.get("/backlinks/{kind}/{target_id}")
    async def backlinks(who: Caller, kind: _Kind, target_id: str, response: Response) -> dict[str, Any]:
        """回查仍可访问的源文件和相关正文。"""
        response.headers["Cache-Control"] = "private, no-store"
        await _check_memory_target(platform, who, kind, target_id)
        items = await discovery.backlinks(who, kind, target_id)
        await _check_memory_target(platform, who, kind, target_id)
        return {"items": items}

    @router.post("/input-context")
    async def scan(who: Caller, body: ContextBody) -> dict[str, Any]:
        """即时查询候选关联，输入片段不持久化。"""
        return {"items": await context.scan(who, body.text, body.file_id, body.revision)}

    @router.post("/input-context/ignore", status_code=204)
    async def ignore(who: Caller, body: IgnoreContextBody) -> Response:
        """记录主人对文件一版的忽略决定。"""
        await context.ignore(who, body.file_id, body.revision, body.key)
        return Response(status_code=204)

    return router


async def _check_memory_target(platform: Platform, who: Caller, kind: _Kind, target_id: str) -> None:
    """人物和公司详情复用记忆自己的可见性校验。"""
    try:
        if kind == "person":
            record = (await platform.people.get_person(who, target_id))["person"]
        elif kind == "organization":
            record = (await platform.people.get_org(who, target_id))["org"]
        else:
            return
    except ConflictError as exc:
        raise NotFoundError("引用对象当前不可用") from exc
    if record["id"] != target_id or record.get("trashed_at") or record.get("merged_into_id"):
        raise NotFoundError("引用对象当前不可用")
