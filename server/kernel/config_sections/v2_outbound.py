"""第二版配置段 ``v2.outbound``：对外渠道（N1）。

建稿与发送只经 N1 的扩展工具 ``outbound_send``、``outbound_reply_invite``，不进命令目录；
命令目录只多一条改稿（裁定 N1-5、N3-3）。
"""

from __future__ import annotations

from server.kernel.config_sections.v2_base import V2Segment


class OutboundSection(V2Segment):
    """``v2.outbound`` 段：对外渠道（N1）。

    Attributes:
        butler_commands: 管家能调的领域命令，只有改稿。
    """

    butler_commands: tuple[str, ...] = ("outbound.edit_draft",)


__all__ = ["OutboundSection"]
