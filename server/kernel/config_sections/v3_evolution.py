"""第三版配置段 ``v3.evolution``：进化流水线与 L0 裁判（E1）。"""

from __future__ import annotations

from pydantic import Field

from server.kernel.config_sections.v3_base import V3Segment


class EvolutionSection(V3Segment):
    """``v3.evolution`` 段：进化流水线与 L0 裁判（E1）。

    Attributes:
        min_l3_closure: 造匠 L3 行为评测闭环率的下限（0–1）。
        max_l3_over_proactive_delta: 过度主动率比基线最多高多少（0–1）。
        share_preview_ttl_minutes: 脱敏分享预览多少分钟内有效（≥ 1）。
    """

    min_l3_closure: float = Field(default=0.80, ge=0.0, le=1.0)
    max_l3_over_proactive_delta: float = Field(default=0.02, ge=0.0, le=1.0)
    share_preview_ttl_minutes: int = Field(default=30, ge=1)


__all__ = ["EvolutionSection"]
