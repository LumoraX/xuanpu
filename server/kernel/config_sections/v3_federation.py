"""第三版配置段 ``v3.federation``：签名身份与互联（O1）。"""

from __future__ import annotations

from pydantic import Field

from server.kernel.config_sections.v3_base import V3Segment


class FederationSection(V3Segment):
    """``v3.federation`` 段：签名身份与互联（O1）。

    Attributes:
        invite_ttl_hours: 组织邀请多少小时内有效（≥ 1）。
        replay_window_seconds: 信封时间戳与本机时钟允许相差多少秒，配合 nonce 防重放（≥ 1）。
        outbox_max_retries: 发件箱一封信封最多重试几次（≥ 0）。
        allow_http_loopback_only: 只许 ``https://`` 与同机 ``loopback://`` 端点，明文 ``http://`` 仅限回环地址。
    """

    invite_ttl_hours: int = Field(default=72, ge=1)
    replay_window_seconds: int = Field(default=300, ge=1)
    outbox_max_retries: int = Field(default=5, ge=0)
    allow_http_loopback_only: bool = True


__all__ = ["FederationSection"]
