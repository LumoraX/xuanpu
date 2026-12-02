"""按 ``v1.core.backend`` 打开主人目录：内存、SQLite（与核心存储同一个库文件）或 Postgres。

Postgres 不在运行时迁移：表由迁移角色在 ``xuanpu migrate`` 里建好。
"""

from __future__ import annotations

from contextlib import asynccontextmanager
from typing import TYPE_CHECKING

from server.kernel.owner.directory_memory import MemoryOwnerDirectory
from server.kernel.storage.opening import core_namespace

if TYPE_CHECKING:
    from collections.abc import AsyncIterator
    from contextlib import AbstractAsyncContextManager
    from pathlib import Path

    from server.kernel.config_sections.core import CoreSection
    from server.kernel.owner.directory import OwnerDirectory

POOL_MIN_SIZE = 1
POOL_MAX_SIZE = 5


@asynccontextmanager
async def _open(core: CoreSection, data_dir: Path) -> AsyncIterator[OwnerDirectory]:
    """按后端打开目录，退出时关掉连接。"""
    if core.backend == "memory":
        yield MemoryOwnerDirectory()
        return
    if core.backend == "sqlite":
        from server.kernel.owner.directory_sqlite import SqliteOwnerDirectory

        sqlite = await SqliteOwnerDirectory.open(core.sqlite_file(data_dir))
        try:
            yield sqlite
        finally:
            await sqlite.close()
        return
    import asyncpg

    from server.kernel.owner.directory_postgres import PostgresOwnerDirectory

    pool = await asyncpg.create_pool(
        core.postgres_dsn, min_size=POOL_MIN_SIZE, max_size=POOL_MAX_SIZE)
    try:
        yield PostgresOwnerDirectory(pool, core_namespace(core))
    finally:
        await pool.close()


def open_owner_directory(
    core: CoreSection, *, data_dir: Path,
) -> AbstractAsyncContextManager[OwnerDirectory]:
    """打开主人目录，用 ``async with`` 取用。

    Args:
        core: ``v1.core`` 配置段，决定后端。
        data_dir: 数据目录（SQLite 缺省库文件在这里）。
    """
    return _open(core, data_dir)


__all__ = ["open_owner_directory"]
