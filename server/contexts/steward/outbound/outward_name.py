"""主人的对外名义 ``StewardOutwardName``：对外上下文 ``OutwardNameSource`` 的真实现（N1 稿第 5.4 节）。

读管家上下文自己的档案 ``ButlerProfile.outward_mode``（取值见 ``steward/domain/soul.py::OUTWARD_MODES``，
主人经 ``steward.set_outward_name`` 改）；没存过档案就是初始档案的默认名义。由组合根交给对外上下文，
对外上下文不 import 管家上下文。
"""

from __future__ import annotations

from typing import TYPE_CHECKING, cast

from server.contexts.steward.domain.soul import OUTWARD_MODES

if TYPE_CHECKING:
    from server.contexts.outbound.api import OutwardMode
    from server.contexts.steward.application.soul_service import SoulService
    from server.kernel.scope import Scope


class StewardOutwardName:
    """按管家档案交回这位主人的对外名义。"""

    def __init__(self, souls: SoulService) -> None:
        """注入魂与档案的读写服务。"""
        self._souls = souls

    async def outward_mode(self, scope: Scope) -> OutwardMode:
        """档案里的对外名义。

        Raises:
            ValueError: 档案里存了不认识的取值（数据坏了，不猜成默认）。
        """
        mode = (await self._souls.profile(scope)).outward_mode
        if mode not in OUTWARD_MODES:
            raise ValueError(f"管家档案里的对外名义不认识：{mode!r}")
        return cast("OutwardMode", mode)


__all__ = ["StewardOutwardName"]
