"""文件与成果的 HTTP 接口（L9，W0b 契约第 9 节）。

- ``GET /v2/files/{file_id}?version=``：文件某一版的字节；``Content-Type`` 取那一版的，
  ``Content-Disposition: attachment; filename*=UTF-8''<百分号编码的名字>``，一律带
  ``X-Content-Type-Options: nosniff``；浏览器能当活内容执行的类型（html、svg、xml 等）改用
  ``text/plain; charset=utf-8`` 发出（字节不变）：匠人与外来文件都不可信，不让它在本站源下跑脚本；
- ``GET /v2/artifacts/{artifact_id}``：一份成果的概况与它所在文件的全部版本；
- ``GET /v2/workshop/consults/{consult_id}``（第 3 波 N7，``v2.research`` 生效时才有，否则 404）：一场会诊的
  进展与结论；没有或不是本主人的 404 ``consult_not_found``。

只读，经组合根里的 ``VaultApi`` / ``VaultArtifacts`` 端口，带主人的作用域读。别人的、没有的、已删的
都抛 ``NotFoundError``，应用统一回 404，不说它在不在。
"""

from __future__ import annotations

from typing import TYPE_CHECKING, Annotated, Any, cast
from urllib.parse import quote

from fastapi import APIRouter, Query, Response

from server.api.v2._v2 import v2_active
from server.api.v2.forms import ScopeDep  # noqa: TC001 —— FastAPI 运行时要解析依赖
from server.contexts.vault.api import VaultApi, VaultArtifacts
from server.contexts.workshop.api import ConsultId
from server.contexts.workshop.application.ports import ConsultViews
from server.kernel.errors import NotFoundError

if TYPE_CHECKING:
    from server.composition import Composer

__all__ = ["ConsultNotFound", "router"]


class ConsultNotFound(NotFoundError):
    """没有这场会诊（或不是本主人的）。"""

    code = "consult_not_found"


def content_disposition(name: str) -> str:
    """下载头：按 RFC 6266 / 5987 写 ``filename*``，名字整个百分号编码（中文、引号都安全）。"""
    return f"attachment; filename*=UTF-8''{quote(name, safe='')}"


ACTIVE_TYPES = frozenset({
    "text/html", "application/xhtml+xml", "image/svg+xml", "text/xml", "application/xml",
    "text/javascript", "application/javascript", "application/ecmascript", "text/ecmascript",
    "application/x-javascript", "text/xsl"})
"""浏览器可能当活内容渲染、执行脚本的类型；下载时一律改成纯文本发出。"""


def served_type(content_type: str) -> str:
    """下载时发出的 ``Content-Type``：活内容类型换成 ``text/plain; charset=utf-8``，其余照原样。

    选纯文本而不是 ``application/octet-stream``：误被内嵌打开时也只显示源码，不执行。
    """
    base = content_type.split(";", 1)[0].strip().lower()
    if base in ACTIVE_TYPES or base.endswith("+xml"):
        return "text/plain; charset=utf-8"
    return content_type


def router(composer: Composer) -> APIRouter:
    """文件字节与成果概况两条接口。"""
    api = APIRouter()

    def vault() -> VaultApi:
        """组合根里的资料库。"""
        return cast("VaultApi", composer.port(VaultApi))

    def artifacts() -> VaultArtifacts:
        """组合根里的成果入口。"""
        return cast("VaultArtifacts", composer.port(VaultArtifacts))

    @api.get("/files/{file_id}")
    async def get_file(file_id: str, scope: ScopeDep,
                       version: Annotated[int | None, Query(ge=1)] = None) -> Response:
        """文件某一版（不给取最新）的字节；已删的与不存在的一样 404。"""
        content = await vault().get(scope, file_id, version=version)
        return Response(content=content.data, media_type=served_type(content.ref.content_type),
                        headers={"Content-Disposition": content_disposition(content.ref.name),
                                 "X-Content-Type-Options": "nosniff"})

    @api.get("/artifacts/{artifact_id}")
    async def get_artifact(artifact_id: str, scope: ScopeDep) -> dict[str, Any]:
        """一份成果；所在文件已删也当作没有。"""
        info = await artifacts().artifact(scope, artifact_id)
        if (await artifacts().info(scope, info.file_id)).deleted_at is not None:
            raise NotFoundError(f"没有成果 {artifact_id}")
        return {
            "id": info.id, "file_id": info.file_id, "version": info.version, "name": info.name,
            "content_type": info.content_type, "job_id": info.job_id,
            "commission_id": info.commission_id, "artisan_id": info.artisan_id,
            "created_at": info.created_at.isoformat(),
            "versions": [{"version": v.version, "name": v.name,
                          "content_type": v.content_type, "size": v.size}
                         for v in info.versions]}

    if v2_active(composer, "research"):
        _consult_route(api, composer)
    return api


def _consult_route(api: APIRouter, composer: Composer) -> None:
    """会诊查询（第 3 波 N7）：契约稿第 13.1 节的形状。"""
    @api.get("/workshop/consults/{consult_id}")
    async def get_consult(consult_id: str, scope: ScopeDep) -> dict[str, Any]:
        """一场会诊：问题、状态、参与匠人、结论、一致与分歧、成果。"""
        views = cast("ConsultViews", composer.port(ConsultViews))
        try:
            return await views.consult_view(scope, ConsultId(consult_id))
        except NotFoundError as exc:
            raise ConsultNotFound(f"没有会诊 {consult_id}") from exc
