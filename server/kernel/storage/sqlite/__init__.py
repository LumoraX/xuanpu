"""存储端口的 SQLite 实现：自托管单人安装用，文档、事件、全文检索与对象一个库一个目录。"""

from __future__ import annotations

import logging
from datetime import UTC, datetime
from typing import TYPE_CHECKING

from server.kernel.storage.sqlite import inventory
from server.kernel.storage.sqlite.blobs import SqliteBlobs
from server.kernel.storage.sqlite.connection import SqliteDb
from server.kernel.storage.sqlite.documents import (
    SqliteReadOnlyDocuments,
    SqliteUnitOfWork,
    read_events,
)
from server.kernel.storage.sqlite.index import SqliteTextIndex

if TYPE_CHECKING:
    from collections.abc import AsyncIterator, Callable, Collection, Sequence
    from pathlib import Path

    from server.kernel.events.envelope import EventEnvelope
    from server.kernel.events.ports import EventReader
    from server.kernel.scope import OwnerId, Scope
    from server.kernel.storage.ports import (
        BlobStore,
        DocumentStore,
        OwnerInventory,
        Storage,
        StoredBlob,
        TextIndex,
    )

logger = logging.getLogger(__name__)


class SqliteStorage:
    """存储端口的 SQLite 实现；用 ``await SqliteStorage.open(...)`` 创建，用完 ``close()``。"""

    def __init__(self, db: SqliteDb, blob_dir: Path,
                 clock: Callable[[], datetime] | None = None) -> None:
        """组装各端口；请用 ``open`` 而不是直接构造。"""
        self._db = db
        self._clock = clock or (lambda: datetime.now(UTC))
        self._listeners: list[Callable[[OwnerId, int], None]] = []
        self.documents: DocumentStore = SqliteReadOnlyDocuments(db)
        self.blobs: BlobStore = SqliteBlobs(db, blob_dir)
        self.index: TextIndex = SqliteTextIndex(db)

    @classmethod
    async def open(cls, path: Path, *, blob_dir: Path,
                   clock: Callable[[], datetime] | None = None,
                   migration_sets: Sequence[str] = ("core",)) -> SqliteStorage:
        """打开（必要时新建并按 ``migration_sets`` 迁移）库文件；``clock`` 须返回带时区的时间。

        ``migration_sets`` 是 ``core`` 加各线声明的集合（``Composer.migration_sets()``）；
        没有 SQLite 脚本的集合什么都不执行。
        """
        blob_dir.mkdir(parents=True, exist_ok=True)
        return cls(await SqliteDb.open(path, migration_sets=migration_sets), blob_dir, clock)

    async def close(self) -> None:
        """关闭库连接。"""
        await self._db.close()

    def unit_of_work(self, scope: Scope) -> SqliteUnitOfWork:
        """开一个事务；同一个任务里不要嵌套开事务（写锁不可重入）。"""
        return SqliteUnitOfWork(self._db, scope, self._clock, self._notify)

    async def owners(self) -> AsyncIterator[OwnerId]:
        """有文档或事件的主人，按 id 排序。"""
        cur = await self._db.reader.execute(
            "SELECT owner_id FROM xp_documents UNION SELECT owner_id FROM xp_events "
            "ORDER BY owner_id")
        for row in await cur.fetchall():
            yield row[0]

    def on_commit(self, listener: Callable[[OwnerId, int], None]) -> None:
        """登记提交回调。"""
        self._listeners.append(listener)

    def _notify(self, owner_id: OwnerId, max_seq: int) -> None:
        """提交后回调各监听者；某个监听者出错只记日志，不影响已提交的事务与其他监听者。"""
        for listener in list(self._listeners):
            try:
                listener(owner_id, max_seq)
            except Exception:
                logger.exception("提交回调出错（主人 %s，seq %s）", owner_id, max_seq)

    # ---- OwnerInventory：只给导出与注销用 ----

    async def collections(self, scope: Scope) -> list[str]:
        """这位主人有文档的集合，升序。"""
        return await inventory.collections(self._db, scope)

    async def index_entries(self, scope: Scope) -> list[tuple[str, str]]:
        """这位主人的全部索引条目，升序。"""
        return await inventory.index_entries(self._db, scope)

    async def stored_blobs(self, scope: Scope) -> list[StoredBlob]:
        """这位主人的全部对象，按 key 升序。"""
        return await inventory.stored_blobs(self._db, scope)

    async def erase_events(self, scope: Scope) -> None:
        """删掉这位主人的全部事件与序号。"""
        await inventory.erase_events(self._db, scope)

    async def read(self, scope: Scope, *, after_seq: int = 0, limit: int = 500,
                   types: Collection[str] | None = None) -> list[EventEnvelope]:
        """``EventReader``：读某主人 ``after_seq`` 之后的已提交事件，按 seq 升序。"""
        return await read_events(self._db.reader, scope, after_seq=after_seq, limit=limit,
                                 types=types)


if TYPE_CHECKING:

    def _conforms(storage: SqliteStorage) -> Storage:
        """静态检查：``SqliteStorage`` 满足 ``Storage`` 端口。"""
        return storage

    def _conforms_reader(storage: SqliteStorage) -> EventReader:
        """静态检查：``SqliteStorage`` 满足 ``EventReader`` 端口。"""
        return storage

    def _conforms_inventory(storage: SqliteStorage) -> OwnerInventory:
        """静态检查：``SqliteStorage`` 满足 ``OwnerInventory``。"""
        return storage


__all__ = ["SqliteStorage"]
