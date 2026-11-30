"""争用注入：包一层存储，让某次事务内的读返回「过期快照」，确定地造出读后被别人改掉的竞态。

真并发在内存版几乎不交错、SQLite 的事务整段持写锁（不能在事务里暂停），所以不靠调度运气：
测试先在事务外取一份快照，让「别的写者」（触发、另一次改期、取消）完整做完，再 ``stale_next_get``
布防，下一次事务内的 ``get`` 就返回那份过期快照，被测代码随后的写必然撞上 ``VersionConflict``
或 ``NotFound``，必须走重试路径。``conflicts`` 数出实际撞上的次数，用来断言重试路径真的跑过。
定时器实现（含 L3 的真实现）拿到的是这层包装，不用改任何代码。
"""

from __future__ import annotations

from typing import TYPE_CHECKING, Any

from server.kernel.storage.ports import NotFound, VersionConflict

if TYPE_CHECKING:
    from server.kernel.storage.ports import Document, Storage, UnitOfWork

_UNSET: Any = object()


class RaceStorage:
    """包装 ``Storage``：其余属性原样转发，只拦事务内的 ``get``/``put``/``delete``。"""

    def __init__(self, inner: Storage, *, collection: str) -> None:
        """``collection`` 是要注入过期读的集合。"""
        self._inner = inner
        self._collection = collection
        self._stale: Any = _UNSET
        self.conflicts = 0
        """事务内实际撞上的版本冲突或不存在次数。"""

    def __getattr__(self, name: str) -> Any:
        """其余属性（documents、read、owners、close 等）转发给内层存储。"""
        return getattr(self._inner, name)

    def stale_next_get(self, snapshot: Document | None) -> None:
        """布防：下一次事务内对该集合的 ``get`` 返回 ``snapshot``（过期的读）。"""
        self._stale = snapshot

    def take_stale(self, collection: str) -> Any:
        """取走布防的快照；没布防或不是该集合返回 ``_UNSET``。"""
        if collection != self._collection or self._stale is _UNSET:
            return _UNSET
        snapshot, self._stale = self._stale, _UNSET
        return snapshot

    def unit_of_work(self, scope: Any) -> _RaceUow:
        """开事务，返回带注入的包装。"""
        return _RaceUow(self, self._inner.unit_of_work(scope))


class _RaceDocs:
    """事务内的文档存储：``get`` 可返回过期快照，写操作数冲突。"""

    def __init__(self, owner: RaceStorage, inner: Any) -> None:
        """记下外层与内层。"""
        self._owner = owner
        self._inner = inner

    async def get(self, scope: Any, collection: str, id: str) -> Document | None:
        """布防过就返回快照，否则真读。"""
        snapshot = self._owner.take_stale(collection)
        if snapshot is not _UNSET:
            return snapshot  # type: ignore[no-any-return]
        return await self._inner.get(scope, collection, id)  # type: ignore[no-any-return]

    async def put(self, *args: Any, **kwargs: Any) -> Document:
        """真写；撞上冲突就计数并原样抛出。"""
        try:
            return await self._inner.put(*args, **kwargs)  # type: ignore[no-any-return]
        except (VersionConflict, NotFound):
            self._owner.conflicts += 1
            raise

    async def delete(self, *args: Any, **kwargs: Any) -> None:
        """真删；撞上冲突就计数并原样抛出。"""
        try:
            await self._inner.delete(*args, **kwargs)
        except (VersionConflict, NotFound):
            self._owner.conflicts += 1
            raise

    def __getattr__(self, name: str) -> Any:
        """其余方法（query 等）转发。"""
        return getattr(self._inner, name)


class _RaceUow:
    """事务包装：文档存储换成 ``_RaceDocs``，提交时的冲突也计数。"""

    def __init__(self, owner: RaceStorage, inner: UnitOfWork) -> None:
        """记下外层与内层事务。"""
        self._owner = owner
        self._inner = inner
        self.documents = _RaceDocs(owner, inner.documents)
        self.events = inner.events

    async def __aenter__(self) -> _RaceUow:
        """进入内层事务。"""
        await self._inner.__aenter__()
        self.documents = _RaceDocs(self._owner, self._inner.documents)
        self.events = self._inner.events
        return self

    async def __aexit__(self, *exc: object) -> None:
        """退出内层事务；提交时抛冲突也计数。"""
        try:
            await self._inner.__aexit__(*exc)
        except (VersionConflict, NotFound):
            if not exc[0]:
                self._owner.conflicts += 1
            raise
