"""第一版（``product_v1``）与第二版的配置：开关与按线分段（规范第 10 节；第二版见 W3-0 契约稿第 12.1 节）。

``ServerConfig.v1`` 是 ``V1Config``：``enabled`` 是总开关，``test_auth`` 只给测试用，其余每条有后端的
线一个字段，各对应本包里同名模块的段落模型，都带默认值——所以没写 ``v1`` 段的旧配置照常加载。
各线只改自己的那个模块，不改本文件与 ``server/kernel/config.py``。

``ServerConfig.v2`` 是 ``V2Config``（``v2.py``）：第二版的总开关（默认关）与七个配置段
（``v2_<段>.py``，各段继承 ``v2_base.V2Segment``）。是否生效一律用 ``v2_active`` 判断。

``ServerConfig.v3`` 是 ``V3Config``（``v3.py``）：第三版的总开关（默认关）与七个配置段
（``v3_<段>.py``，各段继承 ``v3_base.V3Segment``）。是否生效一律用 ``v3_active`` 判断（W4-0 契约稿第 10.1 节）。
"""

from __future__ import annotations

from server.kernel.config_sections._base import LaneSection
from server.kernel.config_sections.agenda import AgendaSection
from server.kernel.config_sections.baseline import BaselineSection
from server.kernel.config_sections.connections import ConnectionsSection
from server.kernel.config_sections.core import CoreSection
from server.kernel.config_sections.events import EventsSection
from server.kernel.config_sections.gate import GateSection
from server.kernel.config_sections.memory import MemorySection
from server.kernel.config_sections.notify import NotifySection
from server.kernel.config_sections.owner import OwnerSection
from server.kernel.config_sections.selfhost import SelfhostSection
from server.kernel.config_sections.steward import StewardSection
from server.kernel.config_sections.usage import UsageSection
from server.kernel.config_sections.v2 import V2_SEGMENTS, V2Config, v2_active
from server.kernel.config_sections.v2_base import V2Segment
from server.kernel.config_sections.v3 import V3_SEGMENTS, V3Config, v3_active
from server.kernel.config_sections.v3_base import V3Segment
from server.kernel.config_sections.workshop import WorkshopSection

LANES: tuple[str, ...] = ("core", "owner", "selfhost", "events", "agenda", "connections", "gate",
                          "memory", "steward", "workshop", "usage", "notify", "baseline")
"""有后端的线：每条一个配置段、一个组合模块（``server/composition/<线>.py``）。``core`` 是 W0b 自己的
核心存储（文档、事件、索引、对象），其余是第 1 波的各线。"""


class V1Config(LaneSection):
    """第一版的开关与各线配置段。

    Attributes:
        enabled: 总开关，默认开（2026-12-02 主人定，第一版未发布）。关着时 ``/v2/`` 下一律 404，
            组合根不接任何实现、不启动工作者，旧部署要回到旧形态就写 ``v1: {enabled: false}``；
            开着时 ``models`` 段可以省略（模型由主人自己填密钥）。
        test_auth: 只给测试用：``/v2/`` 认请求头 ``X-Test-Owner`` 里的主人 id，不验任何凭据。
            正式部署必须关着；L1 换上真的登录后删除。
    """

    enabled: bool = True
    test_auth: bool = False
    core: CoreSection = CoreSection()
    owner: OwnerSection = OwnerSection()
    selfhost: SelfhostSection = SelfhostSection()
    events: EventsSection = EventsSection()
    agenda: AgendaSection = AgendaSection()
    connections: ConnectionsSection = ConnectionsSection()
    gate: GateSection = GateSection()
    memory: MemorySection = MemorySection()
    steward: StewardSection = StewardSection()
    workshop: WorkshopSection = WorkshopSection()
    usage: UsageSection = UsageSection()
    notify: NotifySection = NotifySection()
    baseline: BaselineSection = BaselineSection()

    def section(self, lane: str) -> LaneSection:
        """按线名取配置段；不是 ``LANES`` 里的名字抛 ``KeyError``。"""
        if lane not in LANES:
            raise KeyError(f"没有名为 {lane!r} 的线；可用的有 {', '.join(LANES)}")
        section: LaneSection = getattr(self, lane)
        return section


__all__ = ["LANES", "V2_SEGMENTS", "V3_SEGMENTS", "CoreSection", "LaneSection", "V1Config",
           "V2Config", "V2Segment", "V3Config", "V3Segment", "v2_active", "v3_active"]
