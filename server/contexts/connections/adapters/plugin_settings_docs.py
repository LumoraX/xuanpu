"""插件 Settings 文档存储适配层：按主人隔离保存 schema、非敏感配置与已配置密钥名列表。

文档中绝不保存任何敏感凭据明文；密钥明文仅存于 ``SecretVault``。
"""

from __future__ import annotations

from dataclasses import dataclass
from typing import TYPE_CHECKING, Any

from server.kernel.scope import OWNER_LABEL

if TYPE_CHECKING:
    from server.kernel.scope import Scope
    from server.kernel.storage.ports import DocumentStore

__all__ = ["PLUGIN_SETTINGS", "PluginSettingsDocs", "PluginSettingsRecord"]

PLUGIN_SETTINGS = "connections.plugin_settings"
_PAGE = 200


@dataclass(frozen=True)
class PluginSettingsRecord:
    """持久化的一条插件 Settings 记录（不含任何密钥明文）。"""

    plugin_id: str
    schema: dict[str, Any]
    plain_values: dict[str, Any]
    configured_secrets: tuple[str, ...]
    updated_at: str

    def to_body(self) -> dict[str, Any]:
        """转成可存文档体。"""
        return {
            "plugin_id": self.plugin_id,
            "schema": self.schema,
            "plain_values": self.plain_values,
            "configured_secrets": list(self.configured_secrets),
            "updated_at": self.updated_at,
        }

    @classmethod
    def from_body(cls, body: dict[str, Any], *, plugin_id: str) -> PluginSettingsRecord:
        """从存储文档还原。"""
        return cls(
            plugin_id=plugin_id,
            schema=dict(body["schema"]),
            plain_values=dict(body.get("plain_values", {})),
            configured_secrets=tuple(str(x) for x in body.get("configured_secrets", ())),
            updated_at=str(body["updated_at"]),
        )


class PluginSettingsDocs:
    """``connections.plugin_settings`` 集合的读写封装（无状态）。"""

    async def get(
        self,
        docs: DocumentStore,
        scope: Scope,
        plugin_id: str,
    ) -> tuple[PluginSettingsRecord, int] | None:
        """按插件 id 读记录与版本号；不存在返回 None。"""
        doc = await docs.get(scope, PLUGIN_SETTINGS, plugin_id)
        if doc is None:
            return None
        return PluginSettingsRecord.from_body(doc.body, plugin_id=doc.id), doc.version

    async def list_all(self, docs: DocumentStore, scope: Scope) -> list[PluginSettingsRecord]:
        """列出当前主人全部已登记的插件设置，按插件 id 升序。"""
        out: list[PluginSettingsRecord] = []
        after: str | None = None
        while True:
            page = await docs.query(
                scope, PLUGIN_SETTINGS, order_by="plugin_id", limit=_PAGE, after=after
            )
            for item in page.items:
                out.append(PluginSettingsRecord.from_body(item.body, plugin_id=item.id))
            if page.next_after is None:
                return out
            after = page.next_after

    async def put(
        self,
        docs: DocumentStore,
        scope: Scope,
        record: PluginSettingsRecord,
        *,
        expected_version: int | None,
    ) -> int:
        """新建或按版本更新插件设置记录。"""
        doc = await docs.put(
            scope,
            PLUGIN_SETTINGS,
            record.plugin_id,
            record.to_body(),
            label=OWNER_LABEL,
            expected_version=expected_version,
        )
        return doc.version

    async def delete(
        self,
        docs: DocumentStore,
        scope: Scope,
        plugin_id: str,
        *,
        expected_version: int,
    ) -> None:
        """按版本删除插件设置记录。"""
        await docs.delete(scope, PLUGIN_SETTINGS, plugin_id, expected_version=expected_version)
