"""存储端口的 Postgres 实现：云服务用，许多主人同一个库，按主人开行级安全隔离。

表由迁移集合 ``core`` 建（``migrations/core/0001_documents_and_events.postgres.sql``）；本类不跑迁移，
部署时先用迁移角色执行 ``opening.migrate_core``（即 ``apply_postgres(..., ledger=CORE_LEDGER)``，
台账是核心自己的 ``xp_core_schema_migrations``，不要省掉 ``ledger``），再用
``await PostgresStorage.open(...)`` 打开（打开时核对角色设置）。

角色要求（行级安全才真正起作用；``open`` 与第一次 ``owners()`` 都会核对，不满足抛
``RoleSetupError``，见 ``roles.py``）：

- 运行时连接池用的角色不能是超级用户，也不能有 ``BYPASSRLS``（这两种角色总是绕过行级安全，
  即使表上 ``FORCE``）；它要有核心表的增删改查权限与 ``owner_ids()`` 函数的执行权限。
- ``owners()`` 调的是迁移建的安全定义函数，以函数属主（迁移角色）的身份执行：迁移角色要能绕过
  行级安全（超级用户或 ``BYPASSRLS``），否则这个函数什么都查不到。函数只返回主人 id。

``unit_of_work`` 占用池里的一条连接直到事务结束；事务里经 ``storage.documents``、``storage.index``
读（读已提交的数据）还要另取一条，所以池的上限要大于同时开着的事务数。取连接带时限
（``acquire_timeout``，缺省 10 秒），等不到抛 ``PoolTimeout``，不会一直挂住。
"""

from __future__ import annotations

import logging
from datetime import UTC, datetime
from typing import TYPE_CHECKING

from server.kernel.scope import OwnerId
from server.kernel.storage.postgres import inventory
from server.kernel.storage.postgres.blobs import PostgresBlobs
from server.kernel.storage.postgres.connection import DEFAULT_ACQUIRE_TIMEOUT, PgDb, PoolTimeout
from server.kernel.storage.postgres.documents import (
    PostgresReadOnlyDocuments,
    PostgresUnitOfWork,
    read_events,
)
from server.kernel.storage.postgres.index import PostgresTextIndex
from server.kernel.storage.postgres.roles import RoleSetupError, check_roles

if TYPE_CHECKING:
    from collections.abc import AsyncIterator, Callable, Collection

    import asyncpg
    from taifeng_stores import SqlNamespace

    from server.kernel.events.envelope import EventEnvelope
    from server.kernel.events.ports import EventReader
    from server.kernel.scope import Scope
    from server.kernel.storage.objectstore.base import ObjectStore
    from server.kernel.storage.ports import (
        BlobStore,
        DocumentStore,
        OwnerInventory,
        Storage,
        StoredBlob,
        TextIndex,
    )

logger = logging.getLogger(__name__)


class PostgresStorage:
    """存储端口的 Postgres 实现。

    ``blobs`` 是存对象字节的对象存储（``LocalObjectStore`` 或 ``S3ObjectStore``）；对象的元数据
    在库里，由本类建的 ``PostgresBlobs`` 管，这样对象写才能并入 ``unit_of_work``（约定 14）。
    """

    def __init__(self, pool: asyncpg.Pool, namespace: SqlNamespace, *, blobs: ObjectStore,
                 clock: Callable[[], datetime] | None = None,
                 acquire_timeout: float = DEFAULT_ACQUIRE_TIMEOUT) -> None:
        """组装各端口；``clock`` 须返回带时区的时间；``acquire_timeout`` 是取连接的时限（秒）。"""
        self._db = PgDb(pool, namespace, acquire_timeout=acquire_timeout)
        self._namespace = namespace
        self._roles_checked = False
        self._clock = clock or (lambda: datetime.now(UTC))
        self._listeners: list[Callable[[OwnerId, int], None]] = []
        self.documents: DocumentStore = PostgresReadOnlyDocuments(self._db)
        self.blobs: BlobStore = PostgresBlobs(self._db, blobs)
        self.index: TextIndex = PostgresTextIndex(self._db)

    @classmethod
    async def open(cls, pool: asyncpg.Pool, namespace: SqlNamespace, *, blobs: ObjectStore,
                   clock: Callable[[], datetime] | None = None,
                   acquire_timeout: float = DEFAULT_ACQUIRE_TIMEOUT) -> PostgresStorage:
        """组装并核对角色设置；角色不满足行级安全的要求抛 ``RoleSetupError``。"""
        storage = cls(pool, namespace, blobs=blobs, clock=clock, acquire_timeout=acquire_timeout)
        await storage.check_roles()
        return storage

    async def check_roles(self) -> None:
        """核对运行时角色不绕过行级安全、``owner_ids()`` 的属主能绕过；不满足抛 ``RoleSetupError``。"""
        async with self._db.connection() as conn:
            await check_roles(conn, self._namespace)
        self._roles_checked = True

    def unit_of_work(self, scope: Scope) -> PostgresUnitOfWork:
        """开一个事务；同一上下文里不能嵌套。"""
        return PostgresUnitOfWork(self._db, scope, self._clock, self._notify)

    async def owners(self) -> AsyncIterator[OwnerId]:
        """有文档或事件的主人，按 id（码位序）排序；经安全定义函数，只拿得到主人 id。

        第一次调用前先核对角色设置：函数属主受行级安全约束时这里会悄悄返回空，所以宁可报错。
        """
        if not self._roles_checked:
            await self.check_roles()
        async with self._db.connection() as conn:
            rows = await conn.fetch(
                f'SELECT o FROM {self._db.tables.owner_ids}() AS o ORDER BY o COLLATE "C"')
        for row in rows:
            yield OwnerId(row[0])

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
        async with self._db.read(scope.owner_id) as conn:
            return await read_events(conn.fetch, self._db.tables, scope, after_seq=after_seq,
                                     limit=limit, types=types)


if TYPE_CHECKING:

    def _conforms(storage: PostgresStorage) -> Storage:
        """静态检查：``PostgresStorage`` 满足 ``Storage`` 端口。"""
        return storage

    def _conforms_reader(storage: PostgresStorage) -> EventReader:
        """静态检查：``PostgresStorage`` 满足 ``EventReader`` 端口。"""
        return storage

    def _conforms_inventory(storage: PostgresStorage) -> OwnerInventory:
        """静态检查：``PostgresStorage`` 满足 ``OwnerInventory``。"""
        return storage


__all__ = ["PoolTimeout", "PostgresStorage", "RoleSetupError"]
