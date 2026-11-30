"""各上下文假实现共用的小盒子：把值对象存进 ``MemoryStorage`` 的文档里，隔离由存储保证。

重要：文档正文是 pickle 再 base64 的对象，这只是**测试里图省事的做法，不是数据格式**。
真实现必须存「模型导出的 JSON」，这样 ``query`` 的条件与 ``TextIndex`` 才能用得上；
不要照着这里的存法写真实现，也不要依赖正文里的 ``blob`` 字段。
"""

from __future__ import annotations

import base64
import pickle  # noqa: S403 —— 只还原本进程自己存的值对象
from typing import TYPE_CHECKING, Any

from server.kernel.scope import OWNER_LABEL

if TYPE_CHECKING:
    from server.kernel.scope import Label, Scope
    from server.kernel.storage.memory import MemoryStorage


class DocBox:
    """一个集合：按主人隔离的「id → 值对象」。"""

    def __init__(self, storage: MemoryStorage, collection: str) -> None:
        """绑定存储与集合名。"""
        self._storage = storage
        self._collection = collection

    async def get(self, scope: Scope, id: str) -> Any | None:
        """读一个；不存在（或属于别的主人）返回 None。"""
        doc = await self._storage.documents.get(scope, self._collection, id)
        return None if doc is None else _decode(doc.body["blob"])

    async def label(self, scope: Scope, id: str) -> Label | None:
        """一个的标签；不存在（或属于别的主人）返回 None。"""
        doc = await self._storage.documents.get(scope, self._collection, id)
        return None if doc is None else doc.label

    async def put(self, scope: Scope, id: str, value: Any, *, label: Label | None = None) -> None:
        """新建或覆盖一个；不给 ``label`` 时新建用主人标签、覆盖沿用原来的标签。"""
        current = await self._storage.documents.get(scope, self._collection, id)
        if label is None:
            label = OWNER_LABEL if current is None else current.label
        body = {"blob": _encode(value)}
        async with self._storage.unit_of_work(scope) as uow:
            await uow.documents.put(scope, self._collection, id, body, label=label,
                                    expected_version=None if current is None else current.version)

    async def delete(self, scope: Scope, id: str) -> None:
        """真删一个；不存在抛 ``NotFound``。"""
        current = await self._storage.documents.get(scope, self._collection, id)
        async with self._storage.unit_of_work(scope) as uow:
            await uow.documents.delete(scope, self._collection, id,
                                       expected_version=0 if current is None else current.version)

    async def all(self, scope: Scope) -> list[Any]:
        """这位主人名下的全部，按 id 排。"""
        out: list[Any] = []
        after: str | None = None
        while True:
            page = await self._storage.documents.query(scope, self._collection, limit=100,
                                                       after=after)
            out.extend(_decode(d.body["blob"]) for d in page.items)
            if page.next_after is None:
                return out
            after = page.next_after


def _encode(value: Any) -> str:
    """值对象 → 文本（仅测试用，见模块说明：不是数据格式）。"""
    return base64.b64encode(pickle.dumps(value)).decode("ascii")


def _decode(text: str) -> Any:
    """文本 → 值对象。"""
    return pickle.loads(base64.b64decode(text))  # noqa: S301
