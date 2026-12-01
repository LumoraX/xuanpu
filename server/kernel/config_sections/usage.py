"""第一版配置段 ``v1.usage``：模型与用量（L10）：密钥、计量与上限。

每个字段都带默认值，并写进运维手册「第一版配置」一节。
"""

from __future__ import annotations

from pydantic import Field

from server.kernel.config_sections._base import LaneSection


class UsageSection(LaneSection):
    """``v1.usage`` 段：模型与用量（L10）：密钥、计量与上限。

    Attributes:
        allow_private_base_url: 自托管写 ``true``，允许接口地址落在回环与私有地址
            （接本机模型）。
        provider_retry_delay_seconds: 429 / 5xx 重试前等多久。
    """

    allow_private_base_url: bool = False
    provider_retry_delay_seconds: float = Field(default=1.0, ge=0)


__all__ = ["UsageSection"]
