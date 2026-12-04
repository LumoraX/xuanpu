"""组合模块 ``research``：第 3 波 N7 读网页（``WebReader`` 真实现 ``GatedWebReader``）。

段开关是 ``v2.research.enabled``，生效还要第一版与第二版总开关都开着（``Composer.v2_active``）；关着时什么都
不登记。读网页挂在主人的搜索连接上（``SearchSwitch``，连接那边交出），每次过闸（``Gate``）。同一个实例另作为
工坊的 ``WebPageReader`` 交出（匠人联网代理要页面里的链接记账本）。工坊侧的接线（名册、联网代理、会诊协调者、
``/v2/workshop/consults``）在 ``composition/workshop.py``。
"""

from __future__ import annotations

from typing import TYPE_CHECKING, cast

from plugins.connections.web.reader import GatedWebReader
from server.composition._clock import clock_of
from server.contexts.workshop.application.ports import WebPageReader
from server.kernel.connectors.web import SearchSwitch, WebReader
from server.kernel.gate.ports import Gate

if TYPE_CHECKING:
    from server.composition import Composer
    from server.kernel.config_sections.v2_research import ResearchSection
    from server.kernel.scope import Scope


class _LazySwitch:
    """``SearchSwitch`` 的外壳：组合时连接那边可能还没交出，到读的时候再取。"""

    def __init__(self, composer: Composer) -> None:
        """记下组合根里的延迟端口。"""
        self._switch = composer.require(SearchSwitch)

    async def is_on(self, scope: Scope) -> bool:
        """转给真开关。"""
        return await self._switch.get().is_on(scope)


def reader_for(composer: Composer, section: ResearchSection) -> GatedWebReader:
    """按 ``v2.research`` 造读网页器。"""
    return GatedWebReader(
        switch=_LazySwitch(composer), gate=composer.require(Gate).get, clock=clock_of(composer),
        max_bytes=section.web_read_max_bytes,
        timeout_seconds=float(section.web_read_timeout_seconds), ports=section.web_read_ports,
        max_redirects=section.web_read_max_redirects, text_chars=section.web_read_text_chars)


def compose(composer: Composer) -> None:
    """段生效时交出 ``WebReader`` 与工坊用的 ``WebPageReader``（同一个实例）。"""
    if not composer.v2_active("research"):
        return
    section = cast("ResearchSection", composer.v2_section("research"))
    reader = reader_for(composer, section)
    composer.provide(WebReader, reader)
    composer.provide(WebPageReader, reader)
