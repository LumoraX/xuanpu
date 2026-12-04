"""向量标记的钩子（N5 设计稿 5.5「建索引的时机」）：账本事务里标脏、撤回与忘掉时同事务删向量。"""

from __future__ import annotations

from typing import TYPE_CHECKING, Protocol

if TYPE_CHECKING:
    from server.contexts.memory.domain.model import AssertionRecord
    from server.kernel.scope import Scope
    from server.kernel.storage.ports import UnitOfWork

__all__ = ["VectorMarks"]


class VectorMarks(Protocol):
    """投影调的向量标记钩子。"""

    async def assertion_changed(self, uow: UnitOfWork, scope: Scope,
                                old: AssertionRecord | None,
                                new: AssertionRecord | None) -> None:
        """一条断言变了：合格的标脏，不合格的或撤回、忘掉的删向量与标记。"""
        ...
