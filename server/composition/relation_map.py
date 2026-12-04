"""组合模块 ``relation_map``：第 3 波 N5（关系图与语义检索）的组合模块（W3-0 建空壳）；段关着时什么都不登记。

段开关是 ``v2.relation_map.enabled``，生效还要第一版与第二版总开关都开着（``Composer.v2_active``）。
N5 在这里接上本段的端口、命令、查询与事件处理器。
"""

from __future__ import annotations

from typing import TYPE_CHECKING

if TYPE_CHECKING:
    from server.composition import Composer


def compose(composer: Composer) -> None:
    """第 3 波 N5 的组合模块（W3-0 建空壳）；段关着时什么都不登记。"""
    if not composer.v2_active("relation_map"):
        return
