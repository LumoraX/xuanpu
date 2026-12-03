"""第一版配置段 ``v1.memory``：记忆（L7）：记什么、怎么检索、怎么忘。

每个字段都要带默认值，并写进运维手册「第一版配置」一节。
"""

from __future__ import annotations

from pydantic import Field

from server.kernel.config_sections._base import LaneSection


class MemorySection(LaneSection):
    """``v1.memory`` 段：记忆（L7）：记什么、怎么检索、怎么忘。

    Attributes:
        people_enabled: 旧的人物接口 ``/v1/people`` 开不开。缺省关着，关着时这组接口与没挂一样（404）；
            第一版的人物走记忆账本，旧接口只为过渡期留着。
        max_entities: 每位主人最多记多少个实体（人、组织等），至少 1；到上限再建明确报错，不丢弃，
            忘掉之后腾出名额。
        max_assertions: 每位主人最多记多少条断言，至少 1；到上限再记明确报错，不丢弃，忘掉之后腾出名额。
    """

    people_enabled: bool = False
    max_entities: int = Field(default=10_000, ge=1)
    max_assertions: int = Field(default=100_000, ge=1)


__all__ = ["MemorySection"]
