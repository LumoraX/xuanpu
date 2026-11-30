"""组合模块 ``steward``：管家（L8）：对话、魂、委托与晨报。

这条线在 ``compose`` 里接上自己的端口实现（``provide``）、声明要用的端口（``require``），登记命令、
查询、事件处理器与工作者；配置取 ``composer.config_section("steward")``。W0b 只建空函数。
"""

from __future__ import annotations

from typing import TYPE_CHECKING

if TYPE_CHECKING:
    from server.composition import Composer


def compose(composer: Composer) -> None:
    """把这条线接进组合根；W0b 时还没有要接的。"""
