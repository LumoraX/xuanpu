"""管家的导出与注销。

``export`` 什么都不写：对话、魂、档案、关注、跟进、晨报都是文档，由通用的
``DocumentExportable`` 一并导出；全文索引是派生数据，也不导出。``erase`` 只补一件事：删掉
全文索引命名空间 ``steward.conversation`` 里这位主人的全部条目（文档与事件由通用注销删）。
"""

from __future__ import annotations

from typing import TYPE_CHECKING

from server.contexts.steward.adapters.documents import CONVERSATION_NS

if TYPE_CHECKING:
    from collections.abc import Callable

    from server.kernel.export import ExportSink
    from server.kernel.scope import Scope
    from server.kernel.storage.ports import OwnerInventory, Storage


class StewardExportable:
    """管家线的 ``Exportable``。"""

    name = "steward"

    def __init__(self, storage: Callable[[], Storage],
                 inventory: Callable[[], OwnerInventory]) -> None:
        """存储与清单都延迟取。"""
        self._storage = storage
        self._inventory = inventory

    async def export(self, scope: Scope, sink: ExportSink) -> None:
        """不写任何东西：文档由通用导出覆盖。"""

    async def erase(self, scope: Scope) -> None:
        """删掉对话全文索引里这位主人的全部条目；可重跑。"""
        for namespace, id in await self._inventory().index_entries(scope):
            if namespace == CONVERSATION_NS:
                await self._storage().index.remove(scope, namespace, id)
