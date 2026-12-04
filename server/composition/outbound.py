"""组合模块 ``outbound``：第 3 波 N1（对外）的组合模块（W3-0 建空壳）；段关着时什么都不登记。

段开关是 ``v2.outbound.enabled``，生效还要第一版与第二版总开关都开着（``Composer.v2_active``）。
N1 在这里接上本段的端口、命令、查询与事件处理器。
"""

from __future__ import annotations

from typing import TYPE_CHECKING

if TYPE_CHECKING:
    from server.composition import Composer


def compose(composer: Composer) -> None:
    """第 3 波 N1 的组合模块（W3-0 建空壳）；段关着时什么都不登记。"""
    if not composer.v2_active("outbound"):
        return
