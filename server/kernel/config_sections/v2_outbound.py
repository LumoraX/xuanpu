"""第二版配置段 ``v2.outbound``：对外渠道（N1）。

建稿与发送只经 N1 的扩展工具 ``outbound_send``、``outbound_reply_invite``，不进命令目录；
命令目录只多一条改稿（裁定 N1-5、N3-3）。
"""

from __future__ import annotations

from pydantic import Field

from server.kernel.config_sections.v2_base import V2Segment


class OutboundSection(V2Segment):
    """``v2.outbound`` 段：对外渠道（N1 稿第 5.9 节）。

    Attributes:
        butler_commands: 管家能调的领域命令，只有改稿。
        invitation_horizon_days: 收到的邀请读今后多少天的。
        invitation_scan_minutes: 有回邀请的长期授权时，多少分钟定时读一次主日历。
        invitation_refresh_minutes: 看邀请列表时，距上次读超过多少分钟就再读一次。
        max_recipients: 一份拟稿收件人加抄送的上限。
        body_max_chars: 正文的字数上限。
        preview_chars: 拟稿卡上正文预览的字数。
        resolve_cache_seconds: 认人结果的缓存秒数。
    """

    butler_commands: tuple[str, ...] = ("outbound.edit_draft",)
    invitation_horizon_days: int = Field(default=30, ge=1, le=365)
    invitation_scan_minutes: int = Field(default=30, ge=1)
    invitation_refresh_minutes: int = Field(default=5, ge=1)
    max_recipients: int = Field(default=20, ge=1, le=20)
    body_max_chars: int = Field(default=20_000, ge=1, le=20_000)
    preview_chars: int = Field(default=500, ge=1)
    resolve_cache_seconds: int = Field(default=60, ge=0)


__all__ = ["OutboundSection"]
