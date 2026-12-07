"""第三版各配置段的基类（W4-0 契约稿第 10.1 节）。

段模块只导入本模块，不导入 ``v3.py``，避免循环。
"""

from __future__ import annotations

from server.kernel.config_sections._base import LaneSection


class V3Segment(LaneSection):
    """第三版的一段：自己的开关，与这一段给管家开放的领域命令。

    Attributes:
        enabled: 段开关，默认开；只有 ``v1.enabled``、``v2.enabled``、``v3.enabled`` 都开着时才生效。
        butler_commands: 这一段生效时管家能经命令目录调的领域命令。
    """

    enabled: bool = True
    butler_commands: tuple[str, ...] = ()


__all__ = ["V3Segment"]
