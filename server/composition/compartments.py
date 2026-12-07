"""组合模块 ``compartments``：第 4 波 O3（隔间、跨隔间与退出）的组合模块（W4-0 建空壳）；段关着时什么都不登记。

段开关是 ``v3.compartments.enabled``，生效还要第一、二、三版总开关都开着（``Composer.v3_active``）。
O3 在这里接上本段的端口、命令、查询与事件处理器。
"""

from __future__ import annotations

from typing import TYPE_CHECKING

if TYPE_CHECKING:
    from server.composition import Composer


def compose(composer: Composer) -> None:
    """第 4 波 O3 的组合模块（W4-0 建空壳）；段关着时什么都不登记。"""
    if not composer.v3_active("compartments"):
        return
