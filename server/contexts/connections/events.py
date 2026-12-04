"""连接的事件类型：导入本模块即登记。载荷只收引用，不收令牌、授权码或外部原文。"""

from __future__ import annotations

from typing import Literal

from pydantic import BaseModel, ConfigDict

from server.kernel.events.registry import event_type


@event_type("connections.ConnectionAdded")
class ConnectionAdded(BaseModel):
    """连上了一家（或补了授权后重新生效）。"""

    model_config = ConfigDict(extra="forbid")

    connection_id: str
    provider: Literal["google", "feishu", "search-key"]


@event_type("connections.ConnectionRemoved")
class ConnectionRemoved(BaseModel):
    """断开了一家；``revoked`` 表示对方那边的授权是否也撤掉了。"""

    model_config = ConfigDict(extra="forbid")

    connection_id: str
    provider: Literal["google", "feishu", "search-key"]
    revoked: bool


@event_type("connections.ConnectionNeedsReauth")
class ConnectionNeedsReauth(BaseModel):
    """授权失效，要主人重新授权。"""

    model_config = ConfigDict(extra="forbid")

    connection_id: str
    provider: Literal["google", "feishu", "search-key"]


@event_type("connections.CapabilityToggled")
class CapabilityToggled(BaseModel):
    """某类能力被打开或关上。"""

    model_config = ConfigDict(extra="forbid")

    connection_id: str
    kind: str
    enabled: bool


@event_type("connections.PrimaryChanged")
class PrimaryChanged(BaseModel):
    """某类以哪一家为准变了；``connection_id`` 为空表示没有正本了。"""

    model_config = ConfigDict(extra="forbid")

    kind: Literal["calendar", "todo", "contact"]
    connection_id: str | None
    previous: str | None


@event_type("connections.SearchChanged")
class SearchChanged(BaseModel):
    """搜索设置变了。"""

    model_config = ConfigDict(extra="forbid")

    enabled: bool
    provider: Literal["search-model", "search-key"]


@event_type("connections.PluginSettingsSaved")
class PluginSettingsSaved(BaseModel):
    """独立插件 Settings 已保存；事件仅记插件名与字段名，绝不记任何配置值或密钥。"""

    model_config = ConfigDict(extra="forbid")

    plugin_id: str
    plain_fields: list[str]
    secret_fields_updated: list[str]


@event_type("connections.PluginSettingsRemoved")
class PluginSettingsRemoved(BaseModel):
    """独立插件 Settings 已移除。"""

    model_config = ConfigDict(extra="forbid")

    plugin_id: str
