"""第一版各线配置段的基类。"""

from __future__ import annotations

from pydantic import BaseModel, ConfigDict


class LaneSection(BaseModel):
    """一条线的配置段：拼错的键要报错，不能被悄悄忽略；加载后不可改。"""

    model_config = ConfigDict(extra="forbid", frozen=True)


__all__ = ["LaneSection"]
