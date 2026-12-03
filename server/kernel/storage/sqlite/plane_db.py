"""SQLite 控制面的库连接：与核心存储同一套连接纪律，但不要求 ``core`` 集合。

``SqliteDb.open`` 只给核心存储用（必须迁 ``core``）；单人自托管的控制面迁的是 ``selfhost`` 集合，
所以在这里用同样的 PRAGMA 与迁移流程打开一个 ``SqliteDb``：WAL、迁移期间 ``busy_timeout``、
之后写连接把 ``busy_timeout`` 设为 0、改由 ``SqliteDb.begin`` 的「不等待加锁、短间隔重试」取写事务。
另外两条连接都开 ``foreign_keys``（控制面的表之间有外键；SQLite 按连接设置，不影响核心存储的连接），
行工厂设为 ``sqlite3.Row``（按列名取值；台账代码按下标取，同样可用）。

与核心存储共用一个库文件（``<data_dir>/xuanpu.db``）时，两边各有一条写连接，靠 ``BEGIN IMMEDIATE``
的重试轮流写；迁移台账 ``schema_migrations`` 按集合分行，两边互不干扰。
"""

from __future__ import annotations

import sqlite3
from typing import TYPE_CHECKING

import aiosqlite

from server.kernel.storage.migrations.runner import apply_sqlite
from server.kernel.storage.sqlite.connection import SqliteDb

if TYPE_CHECKING:
    from collections.abc import Sequence
    from pathlib import Path

    from server.kernel.storage.migrations.runner import Migration


async def open_plane_db(path: Path, *, migration_sets: Sequence[str]) -> SqliteDb:
    """打开（必要时新建）库文件，把 ``migration_sets`` 里的集合按顺序迁到最新。

    连接都是手动事务（autocommit 模式），与 ``SqliteDb.open`` 相同；中途失败时关掉已开的连接再抛。
    """
    writer = await aiosqlite.connect(path, isolation_level=None)
    writer.row_factory = sqlite3.Row
    try:
        await writer.execute("PRAGMA journal_mode=WAL")
        await writer.execute("PRAGMA busy_timeout=10000")
        await writer.execute("PRAGMA synchronous=NORMAL")
        await writer.execute("PRAGMA foreign_keys=ON")
        await apply_sqlite(writer, migration_sets)
        await writer.execute("PRAGMA busy_timeout=0")  # 之后取写事务改用 SqliteDb.begin 的重试
        reader = await aiosqlite.connect(path, isolation_level=None)
    except BaseException:
        await writer.close()
        raise
    reader.row_factory = sqlite3.Row
    try:
        await reader.execute("PRAGMA busy_timeout=10000")
        await reader.execute("PRAGMA foreign_keys=ON")
        await reader.execute("PRAGMA query_only=ON")
    except BaseException:
        await reader.close()
        await writer.close()
        raise
    return SqliteDb(writer, reader)


async def migrate_plane_db(path: Path, *, migration_sets: Sequence[str]) -> list[Migration]:
    """只迁不开：（必要时新建）库文件，把集合迁到最新，交回本次实际执行的迁移（``xuanpu migrate`` 用）。"""
    path.parent.mkdir(parents=True, exist_ok=True)
    conn = await aiosqlite.connect(path, isolation_level=None)
    try:
        await conn.execute("PRAGMA journal_mode=WAL")
        await conn.execute("PRAGMA busy_timeout=10000")
        await conn.execute("PRAGMA foreign_keys=ON")
        return await apply_sqlite(conn, migration_sets)
    finally:
        await conn.close()


__all__ = ["migrate_plane_db", "open_plane_db"]
