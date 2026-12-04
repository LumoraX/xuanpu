"""语义索引的 ``Exportable``（契约稿第 8.3 节，开工前收口 C6）：导出不写东西，注销删干净。

向量从断言算出、可以重建，离开所用的模型也没有用处，所以不进导出包；注销时调索引的 ``erase``
删掉这位主人的全部向量（可以重跑）。
"""

from __future__ import annotations

from typing import TYPE_CHECKING, Protocol

if TYPE_CHECKING:
    from server.contexts.memory.application import Provider
    from server.kernel.export import ExportSink
    from server.kernel.scope import Scope

__all__ = ["ErasableIndex", "VectorExportable"]


class ErasableIndex(Protocol):
    """能注销的向量索引（三份实现都另交 ``erase``）。"""

    async def erase(self, scope: Scope) -> None:
        """删掉这位主人的全部向量。"""
        ...


class VectorExportable:
    """``memory_vector``：导出为空，注销删向量。"""

    name = "memory_vector"

    def __init__(self, index: Provider[ErasableIndex]) -> None:
        """注入向量索引（延迟取）。"""
        self._index = index

    async def export(self, scope: Scope, sink: ExportSink) -> None:
        """不写东西：向量可由断言重建。"""
        return None

    async def erase(self, scope: Scope) -> None:
        """删掉这位主人的全部向量。"""
        await self._index().erase(scope)
