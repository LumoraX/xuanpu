"""第二版配置段 ``v2.relation_map``：关系图与语义检索（N5）。"""

from __future__ import annotations

from pydantic import Field

from server.kernel.config_sections.v2_base import V2Segment


class RelationMapSection(V2Segment):
    """``v2.relation_map`` 段：关系图与语义检索（N5）。

    Attributes:
        max_hops: 关系图最多走几跳。
        vector_max_rows: 每位主人的向量索引最多多少条（1,000–100,000）。
        vector_dims: 向量维数。
        semantic_min_score: 语义检索的最低分。
        index_batches_per_run: 每轮建索引最多处理几批。
        cache_max_mb: 内存缓存上限（MB）。
        context_timeout_seconds: 给管家取上下文的时限（秒）。
        embed_timeout_seconds: 一次向量化的时限（秒）。
        butler_commands: 管家能调的领域命令。
    """

    max_hops: int = 3
    vector_max_rows: int = Field(default=20000, ge=1000, le=100000)
    vector_dims: int = 512
    semantic_min_score: float = 0.30
    index_batches_per_run: int = 10
    cache_max_mb: int = 256
    context_timeout_seconds: float = 2.5
    embed_timeout_seconds: float = 2.5
    butler_commands: tuple[str, ...] = ("memory.link",)


__all__ = ["RelationMapSection"]
