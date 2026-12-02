"""原生个人工作台 HTTP 接口；认证和 CSRF 复用 Caller。"""

from __future__ import annotations

import time
from typing import TYPE_CHECKING, Annotated, Any, Literal
from urllib.parse import quote

from fastapi import APIRouter, Header, Path, Query, Request, Response
from pydantic import Field

from server.api.auth import Caller  # noqa: TC001 — FastAPI运行时解析
from server.contexts.agenda.workspace.file_revision_restore import restore_file_revision
from server.contexts.agenda.workspace.models import (
    FileTodoInput,
    Identifier,
    SettingsData,
    StrictModel,
)
from server.contexts.agenda.workspace.references import parse_file_references
from server.contexts.agenda.workspace.source_materials import SourceMaterials
from server.kernel.errors import InvalidRequestError, NotFoundError

if TYPE_CHECKING:
    from server.platform import Platform


class CreateBody(StrictModel):
    """领域模型在服务层按 kind 再做严格校验。"""

    kind: str
    data: dict[str, Any]
    request_id: str = Field(min_length=1, max_length=128)


class UpdateBody(StrictModel):
    """修改携带明确版本，仅接受该类型的可编辑字段。"""

    data: dict[str, Any]
    version: int = Field(ge=1)


class MoveFileBody(StrictModel):
    """通过明确的父节点和可选同级锚点移动文件。"""

    version: int = Field(ge=1)
    parent_id: Identifier | None
    before_id: Identifier | None = None


class PersonLinksBody(StrictModel):
    """文档或附件的显式人物关联，必须携带当前记录版本。"""

    person_ids: list[str] = Field(default_factory=list, max_length=30)
    version: int = Field(ge=1)


class SettingsBody(SettingsData):
    """个人偏好更新必须提供当前版本。"""

    version: int = Field(ge=1)


async def content(request: Request, maximum: int) -> tuple[bytes, str]:
    """有界流式读取，防止请求先整体载入内存。"""
    chunks: list[bytes] = []
    size = 0
    async for chunk in request.stream():
        size += len(chunk)
        if size > maximum:
            raise InvalidRequestError("单个文件不能超过20 MiB")
        chunks.append(chunk)
    mime = (
        request.headers.get("content-type", "application/octet-stream")
        .split(";", 1)[0]
        .strip()
        .lower()
    )
    return b"".join(chunks), mime


def workspace_router(platform: Platform) -> APIRouter:
    """路由仅翻译请求，不复制领域授权和校验规则。"""
    router = APIRouter(prefix="/v1/workspace")
    service = platform.workspace
    materials = SourceMaterials(service, time.time)

    @router.get("/items")
    async def list_items(
        who: Caller, kind: str | None = None, trashed: bool = False, search: str | None = None
    ) -> dict[str, Any]:
        """列本人工作台记录。"""
        return {"items": await service.list(who, kind=kind, trashed=trashed, search=search)}

    @router.post("/items")
    async def create_item(body: CreateBody, who: Caller) -> dict[str, Any]:
        """创建本人记录。"""
        return await service.create(
            who, body.kind, body.data, body.request_id,
            check_memory_refs=platform.people.require_reference_targets,
        )

    @router.get("/items/{item_id}")
    async def get_item(item_id: str, who: Caller) -> dict[str, Any]:
        """读取单条本人记录。"""
        return await service.get(who, item_id)

    @router.patch("/items/{item_id}")
    async def update_item(item_id: str, body: UpdateBody, who: Caller) -> dict[str, Any]:
        """部分修改记录并检查版本：只改本次带上的字段，没带的保持原值。"""
        return await service.update(
            who, item_id, body.data, body.version,
            check_memory_refs=platform.people.require_reference_targets,
        )

    @router.post("/items/{item_id}/move")
    async def move_file(item_id: str, body: MoveFileBody, who: Caller) -> dict[str, Any]:
        """原子更新文件的上级和同级位置。"""
        return await service.move_file(
            who, item_id, body.version, parent_id=body.parent_id, before_id=body.before_id
        )

    @router.put("/files/{item_id}/people")
    async def associate_people(item_id: str, body: PersonLinksBody, who: Caller) -> dict[str, Any]:
        """显式设置文件的人物关联，保存后不会被后续同名输入自动替换。"""
        for person_id in body.person_ids:
            try:
                await platform.people.get_person(who, person_id)
            except NotFoundError as exc:
                raise InvalidRequestError("人物关联必须指向本人已有的人物") from exc
        return await service.associate_people(who, item_id, body.person_ids, body.version)

    @router.put("/items/{item_id}", deprecated=True)
    async def update_item_put(item_id: str, body: UpdateBody, who: Caller) -> dict[str, Any]:
        """旧客户端的兼容入口，语义与 PATCH 相同（同样只合并带上的字段）；新代码用 PATCH。"""
        return await update_item(item_id, body, who)

    @router.delete("/items/{item_id}")
    async def trash_item(
        item_id: str, who: Caller, version: Annotated[int, Query(ge=1)]
    ) -> dict[str, Any]:
        """递归移入本人回收站。"""
        return await service.trash(who, item_id, version)

    @router.post("/items/{item_id}/restore")
    async def restore_item(
        item_id: str, who: Caller, version: Annotated[int, Query(ge=1)]
    ) -> dict[str, Any]:
        """恢复本人回收批次。"""
        return await service.restore(who, item_id, version)

    @router.post("/files")
    async def upload(
        request: Request, who: Caller, name: str, request_id: str, parent_id: str | None = None,
        references: Annotated[str | None, Header(alias="X-Workspace-References")] = None,
        source: Literal["attachment"] | None = None,
    ) -> dict[str, Any]:
        """上传原始请求体，可将文件置于本人已有的活动文件或旧目录下。"""
        await service.require_employee(who)
        selected = parse_file_references(references)
        body, mime = await content(request, service.max_file_bytes)
        return await service.upload(
            who, name, body, mime, request_id, parent_id,
            references=selected, check_memory_refs=platform.people.require_reference_targets, source=source,
        )

    @router.put("/files/{item_id}/content")
    async def replace_content(
        item_id: str,
        request: Request,
        who: Caller,
        version: Annotated[int, Query(ge=1)],
        request_id: str,
        name: str | None = None,
        references: Annotated[str | None, Header(alias="X-Workspace-References")] = None,
    ) -> dict[str, Any]:
        """增加文件新版本，可在同一事务内更新名称。"""
        await service.require_employee(who)
        selected = parse_file_references(references)
        body, mime = await content(request, service.max_file_bytes)
        return await service.replace_content(
            who, item_id, body, mime, version, request_id, name=name,
            references=selected, check_memory_refs=platform.people.require_reference_targets,
        )

    @router.get("/files/{item_id}/content")
    async def download(
        item_id: str, who: Caller, revision: Annotated[int | None, Query(ge=1)] = None
    ) -> Response:
        """安全下载，不让浏览器以内联文档执行文件内容。"""
        body, mime, name = await service.download(who, item_id, revision)
        return Response(
            body,
            media_type=mime,
            headers={
                "Content-Disposition": "attachment; filename=download; filename*=UTF-8''"
                + quote(name, safe=""),
                "X-Content-Type-Options": "nosniff",
                "Cache-Control": "private, no-store",
                "Content-Security-Policy": "sandbox",
            },
        )

    @router.get("/files/{item_id}/versions")
    async def versions(item_id: str, who: Caller) -> dict[str, Any]:
        """列出本人文件不可变版本。"""
        return {"items": await service.versions(who, item_id)}

    @router.post("/files/{item_id}/versions/{revision}/restore")
    async def restore_revision(
        item_id: str, revision: int, who: Caller,
        version: Annotated[int, Query(ge=1)], request_id: str,
    ) -> dict[str, Any]:
        """把历史正文和引用恢复为新版本。"""
        return await restore_file_revision(service, who, item_id, revision, version, request_id)

    @router.get("/files/{item_id}/todos")
    async def file_todos(item_id: str, who: Caller) -> dict[str, Any]:
        """列出从本人文件录入的待办及最新状态。"""
        return {"items": await service.file_todos(who, item_id)}

    @router.post("/files/{item_id}/todos")
    async def create_file_todo(item_id: str, body: FileTodoInput, who: Caller) -> dict[str, Any]:
        """直接录入原生待办，原子保存该待办的原文版本。"""
        return await service.create_file_todo(
            who, item_id, body, check_memory_refs=platform.people.require_reference_targets,
        )

    @router.get("/files/{item_id}/answers")
    async def file_answers(item_id: str, who: Caller) -> dict[str, Any]:
        """读取本人文件中保存的问题、来源选区和管家回答。"""
        return {"items": await service.file_answers.list(who, item_id)}

    @router.get("/files/{item_id}/todo-lists")
    async def project_todo_lists(item_id: str, who: Caller) -> dict[str, Any]:
        """读取本人文件插入的项目待办清单。"""
        return {"items": await service.project_todo_lists.list(who, item_id)}

    @router.put("/files/{item_id}/todo-lists/{matter_id}")
    async def attach_project_todo_list(
        item_id: str, matter_id: str, who: Caller, version: Annotated[int, Query(ge=1)],
    ) -> dict[str, Any]:
        """在本人文件中插入已有项目的待办清单。"""
        return await service.project_todo_lists.set(who, item_id, matter_id, version, attached=True)

    @router.delete("/files/{item_id}/todo-lists/{matter_id}")
    async def detach_project_todo_list(
        item_id: str, matter_id: str, who: Caller, version: Annotated[int, Query(ge=1)],
    ) -> dict[str, Any]:
        """移除文件中的项目清单关联。"""
        return await service.project_todo_lists.set(who, item_id, matter_id, version, attached=False)

    @router.get("/settings")
    async def settings(who: Caller) -> dict[str, Any]:
        """读取本人助手偏好。"""
        return await service.settings(who)

    @router.put("/settings")
    async def update_settings(body: SettingsBody, who: Caller) -> dict[str, Any]:
        """保存助手偏好并校验版本。"""
        # 只合并本次带上的字段：旧客户端不认识的新字段（如舞台皮肤）不会被默认值覆盖
        return await service.update_settings(
            who, body.model_dump(exclude={"version"}, exclude_unset=True), body.version
        )

    @router.get("/summary")
    async def summary(who: Caller) -> dict[str, Any]:
        """读取本人工作概览与文件空间。"""
        return await service.summary(who)

    @router.get("/messages")
    async def messages(
        who: Caller,
        after_id: Annotated[int, Query(ge=0, le=9223372036854775807)] = 0,
        limit: Annotated[int, Query(ge=1, le=100)] = 100,
        latest: bool = False,
        matter_id: str | None = None,
        before_id: Annotated[int | None, Query(ge=1, le=9223372036854775807)] = None,
        private_only: bool = False,
        source_context_id: Annotated[str | None, Query(min_length=1, max_length=160)] = None,
    ) -> dict[str, Any]:
        """按持久游标读取主对话；写入由助手路由统一管理。"""
        return {
            "items": await service.messages(
                who, after_id, limit, latest=latest, matter_id=matter_id, before_id=before_id,
                private_only=private_only, source_context_id=source_context_id,
            )
        }

    @router.post("/messages/clear")
    async def clear_messages(who: Caller) -> dict[str, Any]:
        """清空当前主对话上下文游标，开启新对话（不影响已保存的人物、事项、提醒与文件）。"""
        return await service.clear_messages(who)

    @router.get("/materials")
    async def source_materials(
        who: Caller, day: Annotated[str | None, Query(pattern=r"^\d{4}-\d{2}-\d{2}$")] = None,
        before: Annotated[str | None, Query(max_length=220)] = None,
        limit: Annotated[int, Query(ge=1, le=100)] = 60,
    ) -> dict[str, Any]:
        """以主人时区回看本人已保存的文件版本、附件、链接和主对话原话。"""
        return await materials.page(who, day=day, before=before, limit=limit)

    @router.get("/materials/messages/{message_id}")
    async def source_message(message_id: Annotated[int, Path(ge=1, le=9223372036854775807)], who: Caller) -> dict[str, Any]:
        """打开本人未清空的对话原文，不载入不相关消息和模型元数据。"""
        return await materials.message(who, message_id)

    return router
