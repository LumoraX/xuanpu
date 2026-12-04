"""第二版（产品的第二个版本）的配置：总开关与七个配置段（W3-0 契约稿第 12.1 节）。

``ServerConfig.v2`` 是 ``V2Config``：``enabled`` 是总开关，默认关；每段一个字段，各对应本包里
``v2_<段>.py`` 的段落模型，都带默认值。第二版建在第一版上：生效要 ``v1.enabled and v2.enabled``，
某一段生效再加 ``v2.<段>.enabled``；代码里一律用 ``v2_active`` 判断，不各自读字段。
注意：配置里的 ``v2`` 指产品的第二个版本，HTTP 的 ``/v2/`` 前缀是接口版本，两者无关。
"""

from __future__ import annotations

from typing import TYPE_CHECKING

from server.kernel.config_sections._base import LaneSection
from server.kernel.config_sections.v2_grants import GrantsSection
from server.kernel.config_sections.v2_inquiry import InquirySection
from server.kernel.config_sections.v2_outbound import OutboundSection
from server.kernel.config_sections.v2_push import PushSection
from server.kernel.config_sections.v2_relation_map import RelationMapSection
from server.kernel.config_sections.v2_research import ResearchSection
from server.kernel.config_sections.v2_silence import SilenceSection

if TYPE_CHECKING:
    # 包的 __init__ 在运行时导入本模块；这里只在类型检查时引用第一版配置，避免循环导入
    from server.kernel.config_sections import V1Config
    from server.kernel.config_sections.v2_base import V2Segment

V2_SEGMENTS: tuple[str, ...] = ("outbound", "grants", "silence", "inquiry", "relation_map", "push",
                                "research")
"""第二版的七个配置段，顺序固定（``butler_commands`` 按它拼）。"""


class V2Config(LaneSection):
    """第二版的开关与七个配置段。

    Attributes:
        enabled: 总开关，默认关；显式写成真时第一版也必须开着（配置校验查）。
        outbound: 对外渠道（N1）。
        grants: 长期授权（N2）。
        silence: 久不回（N3）。
        inquiry: 查证（N4）。
        relation_map: 关系图与语义检索（N5）。
        push: 网页推送（N6）。
        research: 读网页与会诊（N7）。
    """

    enabled: bool = False
    outbound: OutboundSection = OutboundSection()
    grants: GrantsSection = GrantsSection()
    silence: SilenceSection = SilenceSection()
    inquiry: InquirySection = InquirySection()
    relation_map: RelationMapSection = RelationMapSection()
    push: PushSection = PushSection()
    research: ResearchSection = ResearchSection()

    def segment(self, name: str) -> V2Segment:
        """按段名取配置段；不是 ``V2_SEGMENTS`` 里的名字抛 ``KeyError``。"""
        if name not in V2_SEGMENTS:
            raise KeyError(f"第二版没有名为 {name!r} 的配置段；可用的有 {', '.join(V2_SEGMENTS)}")
        section: V2Segment = getattr(self, name)
        return section

    def butler_commands(self) -> tuple[str, ...]:
        """按 ``V2_SEGMENTS`` 的顺序拼起生效各段的 ``butler_commands``；总开关关着交回空元组。"""
        if not self.enabled:
            return ()
        commands: list[str] = []
        for name in V2_SEGMENTS:
            section = self.segment(name)
            if section.enabled:
                commands.extend(section.butler_commands)
        return tuple(commands)


def v2_active(v1: V1Config, v2: V2Config, segment: str | None = None) -> bool:
    """v1.enabled and v2.enabled（and v2.<segment>.enabled）。

    段名先经 ``V2Config.segment`` 查，拼错抛 ``KeyError``（开关关着也一样）。
    """
    on = v1.enabled and v2.enabled
    if segment is None:
        return on
    return v2.segment(segment).enabled and on


__all__ = ["V2_SEGMENTS", "V2Config", "v2_active"]
