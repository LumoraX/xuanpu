"""组合模块 ``plugin_host``：第 4 波 M2（插件出进程与按主人托管）的组合模块（W4-0 建空壳）；段关着时什么都不登记。

段开关是 ``v3.plugin_host.enabled``，生效还要第一、二、三版总开关都开着（``Composer.v3_active``）。
M2 在这里接上本段的端口、命令、查询与事件处理器。
"""

from __future__ import annotations

from typing import TYPE_CHECKING

if TYPE_CHECKING:
    from server.composition import Composer


def compose(composer: Composer) -> None:
    """第 4 波 M2 的组合模块（W4-0 建空壳）；段关着时什么都不登记。"""
    if not composer.v3_active("plugin_host"):
        return
