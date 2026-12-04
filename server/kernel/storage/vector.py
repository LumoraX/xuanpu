"""向量索引的端口与内存版实现（契约稿第 8.3 节；SQLite、Postgres 两份归 N5）。

规则：按 ``owner_id`` 隔离（主人 A 的向量主人 B 搜不到）；只在同一 ``model`` 的向量里搜；
``label.trust == "external"`` 的拒收（ADR 0037 第 6 条：语义索引只建在主人自己的断言与文件上）；
维数与已存的不一致抛 ``ValueError``；每位主人每个命名空间至多 ``max_rows`` 条，再存**新** id 抛
``QuotaExceededError``（更新已存在的 id 不算超额）。注销用的 ``index_entries``、``erase`` 是每份实现
另交的两个方法，不在 ``VectorIndex`` 协议里（开工前收口 C6）。
"""

from __future__ import annotations

import math
from dataclasses import dataclass
from typing import TYPE_CHECKING, Protocol

from server.kernel.errors import QuotaExceededError

if TYPE_CHECKING:
    from server.kernel.models.ports import Vector
    from server.kernel.scope import Label, Scope

DEFAULT_MAX_ROWS = 20_000
"""每位主人每个命名空间至多几条向量。"""


@dataclass(frozen=True)
class VectorHit:
    """一条检索结果。

    Attributes:
        id: 存进去时给的 id。
        score: 余弦相似度，-1..1，结果按它从大到小排。
    """

    id: str
    score: float


class VectorIndex(Protocol):
    """向量索引：按主人、命名空间分开存，按余弦相似度检索。"""

    async def upsert(self, scope: Scope, namespace: str, id: str, vector: Vector, *,
                     model: str, label: Label) -> None:
        """存一条向量；同一 id 再存是更新。"""
        ...

    async def delete(self, scope: Scope, namespace: str, id: str) -> None:
        """删一条向量；没有这条什么也不做。"""
        ...

    async def search(self, scope: Scope, namespace: str, vector: Vector, *,
                     model: str, limit: int = 20) -> list[VectorHit]:
        """在同一模型的向量里按余弦相似度从大到小找。"""
        ...

    async def count(self, scope: Scope, namespace: str) -> int:
        """这个命名空间里有几条。"""
        ...


@dataclass(frozen=True)
class _Row:
    """内存版存的一条。"""

    model: str
    vector: Vector
    label: Label


def _cosine(a: Vector, b: Vector) -> float:
    """两个向量的余弦相似度；有零向量时为 0。"""
    norm = math.sqrt(sum(x * x for x in a)) * math.sqrt(sum(y * y for y in b))
    if norm == 0.0:
        return 0.0
    return sum(x * y for x, y in zip(a, b, strict=True)) / norm


class InMemoryVectorIndex:
    """内存版向量索引：测试与内存存储用，余弦在进程里用纯 Python 算。"""

    def __init__(self, max_rows: int = DEFAULT_MAX_ROWS) -> None:
        """每位主人每个命名空间至多 ``max_rows`` 条。"""
        if max_rows < 1:
            raise ValueError("max_rows 要是正数")
        self._max_rows = max_rows
        self._buckets: dict[tuple[str, str], dict[str, _Row]] = {}
        self._dims: dict[str, int] = {}
        """每位主人已存向量的维数（同一主人的索引只用一个维数）。"""

    def _check_dims(self, scope: Scope, vector: Vector) -> None:
        """维数与这位主人已存的不一致抛 ``ValueError``。"""
        if not vector:
            raise ValueError("向量不能是空的")
        dims = self._dims.get(scope.owner_id)
        if dims is not None and dims != len(vector):
            raise ValueError(f"向量维数 {len(vector)} 与已存的 {dims} 维不一致")

    async def upsert(self, scope: Scope, namespace: str, id: str, vector: Vector, *,
                     model: str, label: Label) -> None:
        """存一条；外来标签拒收，维数不符拒收，新 id 超额抛 ``QuotaExceededError``。"""
        if label.trust == "external":
            raise ValueError("语义索引不收 trust=external 的内容")
        self._check_dims(scope, vector)
        bucket = self._buckets.setdefault((scope.owner_id, namespace), {})
        # 已存在的 id 是更新，不算超额（Review Focus 第 4 条）
        if id not in bucket and len(bucket) >= self._max_rows:
            raise QuotaExceededError(
                f"命名空间 {namespace} 的向量已到上限 {self._max_rows} 条")
        bucket[id] = _Row(model, tuple(vector), label)
        self._dims[scope.owner_id] = len(vector)

    async def delete(self, scope: Scope, namespace: str, id: str) -> None:
        """删一条；没有就什么也不做。"""
        self._buckets.get((scope.owner_id, namespace), {}).pop(id, None)

    async def search(self, scope: Scope, namespace: str, vector: Vector, *,
                     model: str, limit: int = 20) -> list[VectorHit]:
        """同一模型里按余弦相似度从大到小，至多 ``limit`` 条；同分按 id 升序。"""
        if limit < 1:
            raise ValueError("limit 要是正数")
        self._check_dims(scope, vector)
        bucket = self._buckets.get((scope.owner_id, namespace), {})
        hits = [VectorHit(row_id, _cosine(vector, row.vector))
                for row_id, row in bucket.items() if row.model == model]
        hits.sort(key=lambda h: (-h.score, h.id))
        return hits[:limit]

    async def count(self, scope: Scope, namespace: str) -> int:
        """这个命名空间里有几条。"""
        return len(self._buckets.get((scope.owner_id, namespace), {}))

    async def index_entries(self, scope: Scope) -> list[tuple[str, str]]:
        """这位主人存的全部（命名空间，id），升序；导出与注销用。"""
        return sorted((namespace, row_id)
                      for (owner_id, namespace), bucket in self._buckets.items()
                      if owner_id == scope.owner_id for row_id in bucket)

    async def erase(self, scope: Scope) -> None:
        """删掉这位主人的全部向量（注销用），不动别的主人。"""
        for key in [k for k in self._buckets if k[0] == scope.owner_id]:
            del self._buckets[key]
        self._dims.pop(scope.owner_id, None)
