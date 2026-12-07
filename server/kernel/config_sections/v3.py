"""第三版（产品的第三个版本）的配置：总开关与七个配置段（W4-0 契约稿第 10.1 节）。

``ServerConfig.v3`` 是 ``V3Config``：``enabled`` 是总开关，默认关；每段一个字段，各对应本包里
``v3_<段>.py`` 的段落模型，都带默认值。第三版建在第一、二版上：生效要
``v1.enabled and v2.enabled and v3.enabled``，某一段生效再加 ``v3.<段>.enabled``；代码里一律用
``v3_active`` 判断，不各自读字段。
"""

from __future__ import annotations

from typing import TYPE_CHECKING

from server.kernel.config_sections._base import LaneSection
from server.kernel.config_sections.v3_compartments import CompartmentsSection
from server.kernel.config_sections.v3_evolution import EvolutionSection
from server.kernel.config_sections.v3_federation import FederationSection
from server.kernel.config_sections.v3_learning import LearningSection
from server.kernel.config_sections.v3_market import MarketSection
from server.kernel.config_sections.v3_organization import OrganizationSection
from server.kernel.config_sections.v3_plugin_host import PluginHostSection

if TYPE_CHECKING:
    # 包的 __init__ 在运行时导入本模块；这里只在类型检查时引用第一、二版配置，避免循环导入
    from server.kernel.config_sections import V1Config
    from server.kernel.config_sections.v2 import V2Config
    from server.kernel.config_sections.v3_base import V3Segment

V3_SEGMENTS: tuple[str, ...] = ("federation", "organization", "compartments", "market",
                                "plugin_host", "evolution", "learning")
"""第三版的七个配置段，顺序固定（``butler_commands`` 按它拼）。"""


class V3Config(LaneSection):
    """第三版的开关与七个配置段。

    Attributes:
        enabled: 总开关，默认关；显式写成真时第一、二版也必须开着（配置校验查）。
        federation: 签名身份与互联（O1）。
        organization: 组织上下文与席位（O2）。
        compartments: 隔间、跨隔间与退出（O3）。
        market: 官方市场与插件签名（M1）。
        plugin_host: 插件出进程与按主人托管（M2）。
        evolution: 进化流水线与 L0 裁判（E1）。
        learning: 越用越懂与自己长本事（E2）。
    """

    enabled: bool = False
    federation: FederationSection = FederationSection()
    organization: OrganizationSection = OrganizationSection()
    compartments: CompartmentsSection = CompartmentsSection()
    market: MarketSection = MarketSection()
    plugin_host: PluginHostSection = PluginHostSection()
    evolution: EvolutionSection = EvolutionSection()
    learning: LearningSection = LearningSection()

    def segment(self, name: str) -> V3Segment:
        """按段名取配置段；不是 ``V3_SEGMENTS`` 里的名字抛 ``KeyError``。"""
        if name not in V3_SEGMENTS:
            raise KeyError(f"第三版没有名为 {name!r} 的配置段；可用的有 {', '.join(V3_SEGMENTS)}")
        section: V3Segment = getattr(self, name)
        return section

    def butler_commands(self) -> tuple[str, ...]:
        """按 ``V3_SEGMENTS`` 的顺序拼起生效各段的 ``butler_commands``；总开关关着交回空元组。"""
        if not self.enabled:
            return ()
        commands: list[str] = []
        for name in V3_SEGMENTS:
            section = self.segment(name)
            if section.enabled:
                commands.extend(section.butler_commands)
        return tuple(commands)


def v3_active(v1: V1Config, v2: V2Config, v3: V3Config, segment: str | None = None) -> bool:
    """v1.enabled and v2.enabled and v3.enabled（and v3.<segment>.enabled）。

    段名先经 ``V3Config.segment`` 查，拼错抛 ``KeyError``（开关关着也一样）。
    """
    section = v3.segment(segment) if segment is not None else None
    on = v1.enabled and v2.enabled and v3.enabled
    if section is None:
        return on
    return section.enabled and on


__all__ = ["V3_SEGMENTS", "V3Config", "v3_active"]
