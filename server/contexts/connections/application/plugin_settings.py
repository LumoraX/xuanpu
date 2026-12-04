"""独立插件 Settings 应用服务：登记 schema、双端强校验落库、密钥分流进 SecretVault 与沙盒 env 解析。"""

from __future__ import annotations

import json
import logging
from collections.abc import Mapping
from typing import TYPE_CHECKING, Any

from server.contexts.connections.adapters.plugin_settings_docs import (
    PluginSettingsDocs,
    PluginSettingsRecord,
)
from server.contexts.connections.application.tokens import vault_actor
from server.contexts.connections.domain.models import stamp
from server.contexts.connections.domain.plugin_settings import (
    build_plugin_env,
    parse_plugin_settings_schema,
    plugin_secret_name,
    render_plugin_settings,
    validate_plugin_id,
    validate_settings_values,
)
from server.contexts.connections.events import PluginSettingsRemoved, PluginSettingsSaved
from server.kernel.errors import (
    ConflictError,
    InvalidRequestError,
    NotFoundError,
    SecretMissingError,
)
from server.kernel.scope import OWNER_LABEL
from server.kernel.storage.ports import VersionConflict

if TYPE_CHECKING:
    from pathlib import Path

    from server.contexts.connections.application import Clock, Provider
    from server.kernel.scope import Scope
    from server.kernel.secrets import SecretVault
    from server.kernel.storage.ports import Storage

__all__ = ["PluginSettingsService"]

logger = logging.getLogger(__name__)
_DOCS = PluginSettingsDocs()
_TXN_TRIES = 3


class PluginSettingsService:
    """按主人隔离管理独立插件的 Settings schema、普通值与 SecretVault 密钥。"""

    def __init__(
        self,
        *,
        storage: Provider[Storage],
        vault: Provider[SecretVault],
        clock: Clock,
    ) -> None:
        """注入存储、密钥保管库与时钟。"""
        self._storage = storage
        self._vault = vault
        self._clock = clock

    async def register(
        self,
        scope: Scope,
        plugin_id: str,
        raw_schema: Mapping[str, Any],
        *,
        locale: str = "zh",
    ) -> dict[str, Any]:
        """登记或升级某个插件的 ``settings.schema.json``，保留已有兼容字段的普通值与密钥记录。"""
        pid = validate_plugin_id(plugin_id)
        schema = parse_plugin_settings_schema(raw_schema)
        valid_plain_names = {f.name for f in schema.fields if not f.secret}
        valid_secret_names = {f.name for f in schema.fields if f.secret}

        for _ in range(_TXN_TRIES):
            try:
                async with self._storage().unit_of_work(scope) as uow:
                    existing = await _DOCS.get(uow.documents, scope, pid)
                    if existing is None:
                        plain: dict[str, Any] = {}
                        secrets: tuple[str, ...] = ()
                        expected_ver: int | None = None
                    else:
                        prev_rec, expected_ver = existing
                        plain = {
                            k: v for k, v in prev_rec.plain_values.items() if k in valid_plain_names
                        }
                        secrets = tuple(
                            s for s in prev_rec.configured_secrets if s in valid_secret_names
                        )
                    rec = PluginSettingsRecord(
                        plugin_id=pid,
                        schema=schema.raw,
                        plain_values=plain,
                        configured_secrets=secrets,
                        updated_at=stamp(self._clock()),
                    )
                    await _DOCS.put(uow.documents, scope, rec, expected_version=expected_ver)
                return render_plugin_settings(
                    pid,
                    schema,
                    plain_values=rec.plain_values,
                    configured_secrets=frozenset(rec.configured_secrets),
                    locale=locale,
                )
            except VersionConflict:
                continue
        raise ConflictError(f"插件 {pid} 的设置被并发修改，请重试")

    async def register_from_file(
        self,
        scope: Scope,
        plugin_id: str,
        schema_path: Path,
        *,
        locale: str = "zh",
    ) -> dict[str, Any]:
        """从插件目录的 ``settings.schema.json`` 文件加载并登记。"""
        try:
            loaded = json.loads(schema_path.read_text(encoding="utf-8"))
        except (OSError, json.JSONDecodeError) as exc:
            raise InvalidRequestError(f"无法读取插件设置 schema：{exc}") from None
        if not isinstance(loaded, Mapping):
            raise InvalidRequestError("settings.schema.json 顶层必须是 JSON 对象")
        return await self.register(scope, plugin_id, loaded, locale=locale)

    async def list_settings(self, scope: Scope, *, locale: str = "zh") -> list[dict[str, Any]]:
        """列出当前主人全部已登记插件的渲染后 Settings 表单。"""
        records = await _DOCS.list_all(self._storage().documents, scope)
        out: list[dict[str, Any]] = []
        for rec in records:
            schema = parse_plugin_settings_schema(rec.schema)
            out.append(
                render_plugin_settings(
                    rec.plugin_id,
                    schema,
                    plain_values=rec.plain_values,
                    configured_secrets=frozenset(rec.configured_secrets),
                    locale=locale,
                )
            )
        return out

    async def get_settings(
        self,
        scope: Scope,
        plugin_id: str,
        *,
        locale: str = "zh",
    ) -> dict[str, Any]:
        """读取单个插件的渲染后 Settings 表单；不存在抛 NotFoundError。"""
        pid = validate_plugin_id(plugin_id)
        found = await _DOCS.get(self._storage().documents, scope, pid)
        if found is None:
            raise NotFoundError(f"未找到插件 {pid} 的设置定义")
        rec, _ = found
        schema = parse_plugin_settings_schema(rec.schema)
        return render_plugin_settings(
            pid,
            schema,
            plain_values=rec.plain_values,
            configured_secrets=frozenset(rec.configured_secrets),
            locale=locale,
        )

    async def save_settings(
        self,
        scope: Scope,
        plugin_id: str,
        values: Mapping[str, Any],
        *,
        locale: str = "zh",
    ) -> dict[str, Any]:
        """严格校验并保存插件设置：敏感项写入 SecretVault，普通项写入主人文档存储并留痕。"""
        pid = validate_plugin_id(plugin_id)
        found = await _DOCS.get(self._storage().documents, scope, pid)
        if found is None:
            raise NotFoundError(f"未找到插件 {pid} 的设置定义")
        rec, _ = found
        schema = parse_plugin_settings_schema(rec.schema)
        validated = validate_settings_values(
            schema,
            values,
            existing_secrets=frozenset(rec.configured_secrets),
            locale=locale,
        )

        # 先把本次更新的敏感凭据加密写入 SecretVault（仅主人名下隔离作用域）
        vault = self._vault()
        actor = vault_actor(scope)
        for field_name, secret_val in validated.secret_updates.items():
            await vault.put(
                scope.owner_id,
                plugin_secret_name(pid, field_name),
                secret_val,
                actor=actor,
            )

        # 再在事务中落盘非敏感值与已配置密钥名列表，并追加不带值的审计事件
        for _ in range(_TXN_TRIES):
            try:
                async with self._storage().unit_of_work(scope) as uow:
                    current = await _DOCS.get(uow.documents, scope, pid)
                    if current is None:
                        raise NotFoundError(f"未找到插件 {pid} 的设置定义")
                    cur_rec, ver = current
                    updated = PluginSettingsRecord(
                        plugin_id=pid,
                        schema=cur_rec.schema,
                        plain_values=validated.plain_values,
                        configured_secrets=validated.configured_secrets,
                        updated_at=stamp(self._clock()),
                    )
                    await _DOCS.put(uow.documents, scope, updated, expected_version=ver)
                    uow.events.append(
                        "connections.PluginSettingsSaved",
                        PluginSettingsSaved(
                            plugin_id=pid,
                            plain_fields=sorted(validated.plain_values),
                            secret_fields_updated=sorted(validated.secret_updates),
                        ).model_dump(mode="json"),
                        label=OWNER_LABEL,
                    )
                return render_plugin_settings(
                    pid,
                    schema,
                    plain_values=validated.plain_values,
                    configured_secrets=frozenset(validated.configured_secrets),
                    locale=locale,
                )
            except VersionConflict:
                continue
        raise ConflictError(f"插件 {pid} 的设置被并发修改，请重试")

    async def resolve_env(self, scope: Scope, plugin_id: str) -> dict[str, str]:
        """为启动插件沙盒现取现用组装环境变量（普通配置 + 从 SecretVault 现解的敏感凭据）。"""
        pid = validate_plugin_id(plugin_id)
        found = await _DOCS.get(self._storage().documents, scope, pid)
        if found is None:
            raise NotFoundError(f"未找到插件 {pid} 的设置定义")
        rec, _ = found
        schema = parse_plugin_settings_schema(rec.schema)
        vault = self._vault()
        secret_values: dict[str, str] = {}
        for field in schema.fields:
            if not field.secret or field.name not in rec.configured_secrets:
                continue
            try:
                secret_values[field.name] = await vault.get(
                    scope.owner_id,
                    plugin_secret_name(pid, field.name),
                )
            except SecretMissingError:
                logger.warning("插件 %s 的密钥字段 %s 在保管库中已不存在", pid, field.name)
        return build_plugin_env(
            schema,
            plain_values=rec.plain_values,
            secret_values=secret_values,
        )

    async def remove(self, scope: Scope, plugin_id: str) -> None:
        """移除插件设置并清理其在 SecretVault 中的全部密钥。"""
        pid = validate_plugin_id(plugin_id)
        found = await _DOCS.get(self._storage().documents, scope, pid)
        if found is None:
            raise NotFoundError(f"未找到插件 {pid} 的设置定义")
        rec, ver = found

        vault = self._vault()
        for field_name in rec.configured_secrets:
            await vault.delete(scope.owner_id, plugin_secret_name(pid, field_name))

        async with self._storage().unit_of_work(scope) as uow:
            current = await _DOCS.get(uow.documents, scope, pid)
            if current is None:
                return
            _, cur_ver = current
            await _DOCS.delete(uow.documents, scope, pid, expected_version=cur_ver)
            uow.events.append(
                "connections.PluginSettingsRemoved",
                PluginSettingsRemoved(plugin_id=pid).model_dump(mode="json"),
                label=OWNER_LABEL,
            )
        del ver
