"""体验上下文的查询参数模型：概览与舞台。"""

from __future__ import annotations

from pydantic import BaseModel, ConfigDict, Field


class OverviewParams(BaseModel):
    """``experience.overview`` 的参数：没有。"""

    model_config = ConfigDict(extra="forbid")


class StageParams(BaseModel):
    """``experience.stage`` 的参数：``after_seq`` 之后的舞台事件；不给就取最近一批。"""

    model_config = ConfigDict(extra="forbid")
    after_seq: int | None = Field(None, ge=0)


__all__ = ["OverviewParams", "StageParams"]
