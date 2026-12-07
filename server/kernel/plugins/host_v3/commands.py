"""插件宿主的领域命令、表单与查询（M2；W4-0 契约稿第 12.2 节）。

三条命令归「更多 · 连接」（``connections`` 栏），效应均为 ``OWNER_DOMAIN``，``touches={"plugin"}``，
只允许主人本人或经签发的组织唯一管理员调用：
- ``plugins.toggle``（可撤回）
- ``plugins.rollback``
- ``plugins.uninstall``

两条只读查询：
- ``plugins.installed``
- ``plugins.ui_descriptors``
"""

from __future__ import annotations

from dataclasses import asdict
from typing import TYPE_CHECKING, Any, Literal

from pydantic import BaseModel, ConfigDict, Field

from server.kernel.commands import CommandResult, CommandSpec, QuerySpec
from server.kernel.errors import PermissionDeniedError
from server.kernel.forms import form_from_model
from server.kernel.gate.ports import EffectClass
from server.kernel.plugins.host_v3.ui_assets import list_ui_descriptors

if TYPE_CHECKING:
    from collections.abc import Callable

    from pydantic.types import JsonDict

    from server.kernel.commands import CommandContext
    from server.kernel.gate.ports import UndoRegistry
    from server.kernel.plugins.host_v3.lifecycle import OwnerPluginService
    from server.kernel.plugins.ports import InstalledPlugin
    from server.kernel.scope import Scope

SECTION = "connections"


def _label(zh: str, en: str) -> JsonDict:
    """中英双语表单标签。"""
    return {"label": {"zh": zh, "en": en}}


def _require_owner(scope: Scope) -> None:
    """只许主人本人或经签发的组织管理员操作插件（红线 1、W4-0 契约稿第 10.2 节）。"""
    if scope.actor.kind != "owner" or not scope.actor.id:
        raise PermissionDeniedError("只有主人本人或组织管理员才能管理插件")


def serialize_installed(plugin: InstalledPlugin) -> dict[str, Any]:
    """把 ``InstalledPlugin`` 转成稳定的 JSON 视图字典。"""
    raw = asdict(plugin)
    raw["installed_at"] = plugin.installed_at.isoformat()
    raw["granted_permissions"] = plugin.granted_permissions.model_dump(mode="json", by_alias=True)
    return raw


class TogglePluginInput(BaseModel):
    """开关插件的入参。"""

    model_config = ConfigDict(extra="forbid")

    plugin_id: str = Field(min_length=1, max_length=128, json_schema_extra=_label("插件标识", "Plugin ID"))
    enabled: bool = Field(json_schema_extra=_label("启用", "Enabled"))


class RollbackPluginInput(BaseModel):
    """回退插件到上一版本的入参。"""

    model_config = ConfigDict(extra="forbid")

    plugin_id: str = Field(min_length=1, max_length=128, json_schema_extra=_label("插件标识", "Plugin ID"))


class UninstallPluginInput(BaseModel):
    """卸载插件的入参（三选一数据处置）。"""

    model_config = ConfigDict(extra="forbid")

    plugin_id: str = Field(min_length=1, max_length=128, json_schema_extra=_label("插件标识", "Plugin ID"))
    data_action: Literal["keep", "export", "delete"] = Field(
        default="keep",
        json_schema_extra=_label("插件数据处置（保留 / 导出 / 删除）", "Data action (keep / export / delete)"),
    )


class InstalledQueryParams(BaseModel):
    """查询本主人已装插件的参数。"""

    model_config = ConfigDict(extra="forbid")

    kind: Literal["connection", "artisan", "skill", "skin", "detector", "package"] | None = None


class EmptyParams(BaseModel):
    """无参查询。"""

    model_config = ConfigDict(extra="forbid")


class _Handlers:
    """插件命令处理函数集合。"""

    def __init__(
        self,
        service: Callable[[], OwnerPluginService],
        undo: Callable[[], UndoRegistry],
    ) -> None:
        """注入延迟获取的宿主服务与撤回登记处。"""
        self._service = service
        self._undo = undo

    async def toggle(
        self, scope: Scope, payload: BaseModel, ctx: CommandContext
    ) -> CommandResult:
        """启用或停用插件，并登记可撤回句柄。"""
        del ctx
        _require_owner(scope)
        assert isinstance(payload, TogglePluginInput)
        updated = await self._service().set_enabled(scope, payload.plugin_id, enabled=payload.enabled)
        verb = "启用" if payload.enabled else "停用"
        handle = await self._undo().register(
            scope,
            command="plugins.toggle",
            inverse={"plugin_id": payload.plugin_id, "enabled": not payload.enabled},
            summary=f"{verb}插件 {payload.plugin_id}",
        )
        return CommandResult(ok=True, undo=handle, data=serialize_installed(updated))

    async def rollback(
        self, scope: Scope, payload: BaseModel, ctx: CommandContext
    ) -> CommandResult:
        """一键回退到上一版本。"""
        del ctx
        _require_owner(scope)
        assert isinstance(payload, RollbackPluginInput)
        restored = await self._service().rollback_plugin(scope, payload.plugin_id)
        return CommandResult(ok=True, data=serialize_installed(restored))

    async def uninstall(
        self, scope: Scope, payload: BaseModel, ctx: CommandContext
    ) -> CommandResult:
        """卸载插件并按主人指定方式处置命名空间数据。"""
        del ctx
        _require_owner(scope)
        assert isinstance(payload, UninstallPluginInput)
        result = await self._service().uninstall(
            scope, payload.plugin_id, data_action=payload.data_action
        )
        return CommandResult(ok=True, data=result)


def command_specs(
    *,
    service: Callable[[], OwnerPluginService],
    undo: Callable[[], UndoRegistry],
) -> list[CommandSpec]:
    """返回三条插件管理命令及声明式表单。"""
    handlers = _Handlers(service, undo)
    return [
        CommandSpec(
            name="plugins.toggle",
            input_model=TogglePluginInput,
            handler=handlers.toggle,
            form=form_from_model(TogglePluginInput, section=SECTION),
            effect=EffectClass.OWNER_DOMAIN,
            change="modify",
            touches=frozenset({"plugin"}),
            target_field="plugin_id",
            title={"zh": "开关插件", "en": "Toggle plugin"},
            undoable=True,
        ),
        CommandSpec(
            name="plugins.rollback",
            input_model=RollbackPluginInput,
            handler=handlers.rollback,
            form=form_from_model(RollbackPluginInput, section=SECTION),
            effect=EffectClass.OWNER_DOMAIN,
            change="modify",
            touches=frozenset({"plugin"}),
            target_field="plugin_id",
            title={"zh": "回退插件到上一版", "en": "Roll back plugin"},
            undoable=False,
        ),
        CommandSpec(
            name="plugins.uninstall",
            input_model=UninstallPluginInput,
            handler=handlers.uninstall,
            form=form_from_model(UninstallPluginInput, section=SECTION),
            effect=EffectClass.OWNER_DOMAIN,
            change="delete",
            touches=frozenset({"plugin"}),
            target_field="plugin_id",
            title={"zh": "卸载插件", "en": "Uninstall plugin"},
            undoable=False,
        ),
    ]


def query_specs(*, service: Callable[[], OwnerPluginService]) -> list[QuerySpec]:
    """返回已装插件与前端槽位描述符两条查询。"""

    async def installed(scope: Scope, params: BaseModel) -> dict[str, Any]:
        """本主人已安装的插件列表。"""
        assert isinstance(params, InstalledQueryParams)
        items = await service().list_installed(scope, kind=params.kind)
        return {"items": [serialize_installed(item) for item in items]}

    async def ui_descriptors(scope: Scope, params: BaseModel) -> dict[str, Any]:
        """本主人已启用且含前端槽位/皮肤的描述符列表。"""
        del params
        items = await list_ui_descriptors(scope, service().registry)
        return {"items": items}

    return [
        QuerySpec(name="plugins.installed", params_model=InstalledQueryParams, handler=installed),
        QuerySpec(name="plugins.ui_descriptors", params_model=EmptyParams, handler=ui_descriptors),
    ]
