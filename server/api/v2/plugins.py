"""按主人托管插件与前端皮肤静态资源的 HTTP 接口（自动挂到 ``/v2/plugins*``；M2）。

段 ``v3.plugin_host`` 不生效时交回空的 ``APIRouter()``，由 ``/v2`` 兜底一律 404。
路由列表：
- ``GET /v2/plugins``：列出本主人已安装的插件（可选 ``?kind=...``）；
- ``POST /v2/plugins/{plugin_id}/toggle``：启用或停用指定插件（经命令总线，可撤回）；
- ``POST /v2/plugins/{plugin_id}/rollback``：一键退回上一版本（经命令总线）；
- ``DELETE /v2/plugins/{plugin_id}?data_action=keep|export|delete``：卸载插件并处置数据（经命令总线）；
- ``GET /v2/plugins/ui``：返回本主人已启用且含前端槽位/皮肤的描述符（``sandbox_iframe`` 挂载）；
- ``GET /v2/plugins/ui/{plugin_id}/assets/{asset_path:path}``：按主人授权托管沙盒皮肤/插件静态资源，
  响应强制带 ``SANDBOX_CSP``（禁用网络与越权，绝不带 ``allow-same-origin``）与 ``nosniff``。
"""

from __future__ import annotations

from typing import TYPE_CHECKING, Annotated, Any, Literal, cast

from fastapi import APIRouter, Query
from fastapi.responses import Response
from pydantic import BaseModel, ConfigDict

from server.api.v2._v3 import v3_active
from server.api.v2.forms import ScopeDep, result_json
from server.kernel.commands import CommandBus
from server.kernel.errors import NotFoundError
from server.kernel.plugins.host_v3.ui_assets import SANDBOX_CSP
from server.kernel.plugins.ports import OwnerPluginHost

if TYPE_CHECKING:
    from server.composition import Composer

__all__ = ["router"]


class TogglePluginBody(BaseModel):
    """开关插件请求体。"""

    model_config = ConfigDict(extra="forbid")

    enabled: bool


def _bus(composer: Composer) -> CommandBus:
    """取组合根的命令总线。"""
    return cast("CommandBus", composer.port(CommandBus))


def _register_ui_routes(api: APIRouter, composer: Composer) -> None:
    """注册前端槽位描述与沙盒静态资源路由。"""

    @api.get("/plugins/ui")
    async def list_ui(scope: ScopeDep) -> dict[str, Any]:
        """返回本主人已启用且含前端槽位或皮肤的描述符列表。"""
        result = await _bus(composer).query(scope, "plugins.ui_descriptors", {})
        return {"items": result["items"]}

    @api.get("/plugins/ui/{plugin_id}/assets/{asset_path:path}")
    async def ui_asset(plugin_id: str, asset_path: str, scope: ScopeDep) -> Response:
        """按主人授权输出第三方皮肤/前端插件的静态资源（强制沙盒 CSP 头）。"""
        reader = getattr(composer.port(OwnerPluginHost), "read_ui_asset", None)
        if reader is None:
            raise NotFoundError("当前插件宿主不支持前端静态资源托管")
        data, media_type = await reader(scope, plugin_id, asset_path)
        return Response(
            content=data,
            media_type=media_type,
            headers={
                "Content-Security-Policy": SANDBOX_CSP,
                "X-Content-Type-Options": "nosniff",
                "Cache-Control": "private, no-store",
            },
        )


def _register_lifecycle_routes(api: APIRouter, composer: Composer) -> None:
    """注册插件列表、开关、回退与卸载路由。"""

    @api.get("/plugins")
    async def list_plugins(
        scope: ScopeDep,
        kind: Annotated[
            Literal["connection", "artisan", "skill", "skin", "detector", "package"] | None,
            Query(),
        ] = None,
    ) -> dict[str, Any]:
        """列出本主人已安装的插件。"""
        params: dict[str, Any] = {} if kind is None else {"kind": kind}
        result = await _bus(composer).query(scope, "plugins.installed", params)
        return {"items": result["items"]}

    @api.post("/plugins/{plugin_id}/toggle")
    async def toggle_plugin(
        plugin_id: str, body: TogglePluginBody, scope: ScopeDep
    ) -> dict[str, Any]:
        """启用或停用本主人的指定插件。"""
        return result_json(
            await _bus(composer).dispatch(
                scope, "plugins.toggle", {"plugin_id": plugin_id, "enabled": body.enabled}
            )
        )

    @api.post("/plugins/{plugin_id}/rollback")
    async def rollback_plugin(plugin_id: str, scope: ScopeDep) -> dict[str, Any]:
        """将本主人的指定插件一键退回上一版本。"""
        return result_json(
            await _bus(composer).dispatch(scope, "plugins.rollback", {"plugin_id": plugin_id})
        )

    @api.delete("/plugins/{plugin_id}")
    async def uninstall_plugin(
        plugin_id: str,
        scope: ScopeDep,
        data_action: Annotated[Literal["keep", "export", "delete"], Query()] = "keep",
    ) -> dict[str, Any]:
        """卸载指定插件并按 ``data_action`` 保留、导出或删除命名空间数据。"""
        return result_json(
            await _bus(composer).dispatch(
                scope,
                "plugins.uninstall",
                {"plugin_id": plugin_id, "data_action": data_action},
            )
        )


def router(composer: Composer) -> APIRouter:
    """挂载 ``/v2/plugins*`` 路由；段关着时交回空路由。"""
    api = APIRouter()
    if not v3_active(composer, "plugin_host") or "plugins.installed" not in composer.queries():
        return api
    _register_ui_routes(api, composer)
    _register_lifecycle_routes(api, composer)
    return api
