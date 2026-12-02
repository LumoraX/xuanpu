"""按 ``v1.core`` 配置打开核心存储、执行核心与各线的迁移集合。

组合模块 ``server/composition/core.py`` 用 ``open_core_storage`` 登记成异步资源；``xuanpu migrate``
用 ``migrate_core``。三种后端：

- ``memory``：进程内的 ``MemoryStorage``，没有表要迁；
- ``sqlite``：``SqliteStorage``，打开时就把给定的迁移集合迁到最新（单人自托管，库文件归本进程）；
- ``postgres``：``PostgresStorage``，用运行时角色的连接池打开（打开时核对角色）；表由迁移角色在
  ``xuanpu migrate`` 里建，运行时不迁移；台账用核心自己的 ``xp_core_schema_migrations``，与控制面的
  ``xp_schema_migrations`` 分开。对象字节存在平台的对象存储里。
"""

from __future__ import annotations

from contextlib import asynccontextmanager
from typing import TYPE_CHECKING

from taifeng_stores import SqlNamespace

from server.kernel.storage.memory import MemoryStorage
from server.kernel.storage.migrations.runner import apply_postgres, apply_sqlite

if TYPE_CHECKING:
    from collections.abc import AsyncIterator, Sequence
    from pathlib import Path

    from server.kernel.config_sections.core import CoreSection
    from server.kernel.storage.migrations.runner import Migration
    from server.kernel.storage.objectstore import ObjectStore
    from server.kernel.storage.ports import Storage

POOL_MAX_SIZE = 10
"""运行时连接池上限的缺省值（``v1.core.pool_max_size``）；
取不到连接时按 ``pool_acquire_timeout_seconds`` 报 ``PoolTimeout``。"""

CORE_LEDGER = "core_schema_migrations"
"""核心存储自己的迁移台账（表 ``<schema>.xp_core_schema_migrations``）。控制面的台账是
``xp_schema_migrations``；两者分开，核心与控制面可以由不同的迁移角色执行，不会撞上对方表的属主。"""


def core_namespace(section: CoreSection) -> SqlNamespace:
    """核心表的命名空间：配置的 schema，表名前缀 ``xp_``。"""
    return SqlNamespace(schema=section.postgres_schema, prefix="xp_")


@asynccontextmanager
async def open_core_storage(section: CoreSection, *, data_dir: Path,
                            migration_sets: Sequence[str],
                            objects: ObjectStore | None) -> AsyncIterator[Storage]:
    """打开核心存储，退出时关掉。

    Args:
        section: ``v1.core`` 配置段。
        data_dir: 数据目录（SQLite 的缺省库文件在这里）。
        migration_sets: SQLite 打开时要迁的集合（``core`` 在前）；Postgres 不在这里迁。
        objects: Postgres 后端存对象字节的对象存储（平台端口）；别的后端不用。

    Raises:
        ValueError: Postgres 后端却没给对象存储。
        RoleSetupError: Postgres 运行时角色能绕过行级安全，或 ``owner_ids()`` 的属主不能绕过。
    """
    if section.backend == "memory":
        yield MemoryStorage()
        return
    if section.backend == "sqlite":
        from server.kernel.storage.sqlite import SqliteStorage

        sqlite = await SqliteStorage.open(section.sqlite_file(data_dir),
                                          blob_dir=section.blob_dir(data_dir),
                                          migration_sets=migration_sets)
        try:
            yield sqlite
        finally:
            await sqlite.close()
        return
    if objects is None:
        raise ValueError("Postgres 核心存储要对象存储（平台端口 ObjectStore）存对象字节")
    async with _postgres(section, objects) as storage:
        yield storage


@asynccontextmanager
async def _postgres(section: CoreSection, objects: ObjectStore) -> AsyncIterator[Storage]:
    """用运行时角色的连接池打开 Postgres 核心存储。"""
    import asyncpg

    from server.kernel.storage.postgres import PostgresStorage

    pool = await asyncpg.create_pool(section.postgres_dsn, min_size=1, max_size=section.pool_max_size)
    try:
        yield await PostgresStorage.open(pool, core_namespace(section), blobs=objects,
                                         acquire_timeout=section.pool_acquire_timeout_seconds)
    finally:
        await pool.close()


async def migrate_core(section: CoreSection, *, data_dir: Path,
                       migration_sets: Sequence[str]) -> list[Migration]:
    """把核心与各线的迁移集合迁到最新，返回本次实际执行的迁移；内存后端什么都不做。

    Postgres 用迁移角色（``postgres_migrate_dsn``，没给就用运行时的）连接，整批一个事务。
    """
    if section.backend == "memory":
        return []
    if section.backend == "sqlite":
        import aiosqlite

        path = section.sqlite_file(data_dir)
        path.parent.mkdir(parents=True, exist_ok=True)
        conn = await aiosqlite.connect(path, isolation_level=None)
        try:
            await conn.execute("PRAGMA journal_mode=WAL")
            return await apply_sqlite(conn, migration_sets)
        finally:
            await conn.close()
    import asyncpg

    pg = await asyncpg.connect(section.migrate_dsn())
    try:
        return await apply_postgres(pg, core_namespace(section), migration_sets,
                                    ledger=CORE_LEDGER)
    finally:
        await pg.close()


__all__ = ["CORE_LEDGER", "POOL_MAX_SIZE", "core_namespace", "migrate_core", "open_core_storage"]
