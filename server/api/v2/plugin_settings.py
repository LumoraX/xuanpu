"""独立插件 Settings 的 HTTP 接口（自动挂到 ``/v2/plugin-settings``）。

- ``GET /v2/plugin-settings?locale=zh``：列出当前主人全部已登记插件的渲染后 Settings 表单；
- ``POST /v2/plugin-settings/{plugin_id}/schema``：登记或升级插件的 ``settings.schema.json``；
- ``GET /v2/plugin-settings/{plugin_id}?locale=zh``：读取单个插件的 Settings 表单；
- ``PUT /v2/plugin-settings/{plugin_id}?locale=zh``：双端强校验并保存（敏感字段进 SecretVault）；
- ``DELETE /v2/plugin-settings/{plugin_id}``：移除插件设置与对应密钥。
"""

from __future__ import annotations

from typing import TYPE_CHECKING, Annotated, Any, cast

from fastapi import APIRouter, Query, Request
from fastapi.responses import JSONResponse

from server.api.v2._body import json_payload
from server.api.v2.forms import ScopeDep  # noqa: TC001 —— FastAPI 运行时解析 Depends
from server.contexts.connections.application.plugin_settings import PluginSettingsService
from server.contexts.connections.domain.plugin_settings import PluginSettingsValidationError

if TYPE_CHECKING:
    from server.composition import Composer

__all__ = ["router"]


def router(composer: Composer) -> APIRouter:
    """挂载插件 Settings 路由。"""
    api = APIRouter()

    def service() -> PluginSettingsService:
        """从组合根取插件设置服务端口。"""
        return cast("PluginSettingsService", composer.port(PluginSettingsService))

    @api.get("/plugin-settings")
    async def list_plugins(
        scope: ScopeDep,
        locale: Annotated[str, Query()] = "zh",
    ) -> dict[str, Any]:
        """列出当前主人全部已登记插件的 Settings 表单。"""
        return {"plugins": await service().list_settings(scope, locale=locale)}

    @api.post("/plugin-settings/{plugin_id}/schema")
    async def register_schema(
        plugin_id: str,
        request: Request,
        scope: ScopeDep,
        locale: Annotated[str, Query()] = "zh",
    ) -> dict[str, Any]:
        """登记或升级某个插件的 settings.schema.json。"""
        body = await json_payload(request)
        return await service().register(scope, plugin_id, body, locale=locale)

    @api.get("/plugin-settings/{plugin_id}")
    async def get_plugin(
        plugin_id: str,
        scope: ScopeDep,
        locale: Annotated[str, Query()] = "zh",
    ) -> dict[str, Any]:
        """读取单个插件的 Settings 表单（敏感项不回显明文）。"""
        return await service().get_settings(scope, plugin_id, locale=locale)

    @api.put("/plugin-settings/{plugin_id}", response_model=None)
    async def save_plugin(
        plugin_id: str,
        request: Request,
        scope: ScopeDep,
        locale: Annotated[str, Query()] = "zh",
    ) -> dict[str, Any] | JSONResponse:
        """校验并保存插件 Settings；字段校验失败时返回 400 + 逐字段错误映射。"""
        body = await json_payload(request)
        raw_values = body.get("values")
        values: dict[str, Any] = raw_values if isinstance(raw_values, dict) else body
        try:
            return await service().save_settings(scope, plugin_id, values, locale=locale)
        except PluginSettingsValidationError as exc:
            return JSONResponse(
                {
                    "error": {
                        "code": exc.code,
                        "message": str(exc),
                        "field_errors": exc.field_errors,
                    }
                },
                status_code=400,
            )

    @api.delete("/plugin-settings/{plugin_id}")
    async def delete_plugin(plugin_id: str, scope: ScopeDep) -> dict[str, Any]:
        """删除插件设置并清理保管库中对应密钥。"""
        await service().remove(scope, plugin_id)
        return {"ok": True, "plugin_id": plugin_id}

    return api
