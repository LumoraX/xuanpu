"""插件与市场的事件类型（W4-0 契约稿第 9.2 节）：导入本模块即登记，M1、M2 发出。

都不上舞台（主人自己的管理操作）。载荷只放引用；每个模型都 ``extra="forbid"``。
"""

from __future__ import annotations

from typing import Annotated

from pydantic import BaseModel, ConfigDict, Field, StringConstraints

from server.kernel.events.registry import event_type
from server.kernel.plugins.ports import (  # noqa: TC001 —— pydantic 运行时要解析注解
    PluginSource,
    UninstallDataAction,
)

_Warning = Annotated[str, StringConstraints(max_length=200)]


@event_type("plugins.MarketRiskPending")
class MarketRiskPending(BaseModel):
    """市场之外的包预检完了，等主人确认风险（M1 发出；对话里配一张 ``market_risk`` 卡）。"""

    model_config = ConfigDict(extra="forbid")

    install_token: str
    plugin_id: str
    version: str
    warnings: list[_Warning] = Field(max_length=50)


@event_type("plugins.PluginInstalled")
class PluginInstalled(BaseModel):
    """装好了一个插件（升级时 ``previous_version`` 是旧版本）。"""

    model_config = ConfigDict(extra="forbid")

    plugin_id: str
    version: str
    source: PluginSource
    previous_version: str | None = None


@event_type("plugins.PluginToggled")
class PluginToggled(BaseModel):
    """开或关了一个插件。"""

    model_config = ConfigDict(extra="forbid")

    plugin_id: str
    version: str
    source: PluginSource
    enabled: bool


@event_type("plugins.PluginRolledBack")
class PluginRolledBack(BaseModel):
    """插件退回了上一版：``version`` 是退回后的版本，``from_version`` 是退掉的版本。"""

    model_config = ConfigDict(extra="forbid")

    plugin_id: str
    version: str
    source: PluginSource
    from_version: str


@event_type("plugins.PluginUninstalled")
class PluginUninstalled(BaseModel):
    """卸掉了一个插件，并按主人选的方式处置了数据。"""

    model_config = ConfigDict(extra="forbid")

    plugin_id: str
    version: str
    source: PluginSource
    data_action: UninstallDataAction


__all__ = [
    "MarketRiskPending", "PluginInstalled", "PluginRolledBack", "PluginToggled",
    "PluginUninstalled",
]
