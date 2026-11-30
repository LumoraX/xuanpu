"""SQLite 连接：一条写连接（串行）加一条只读连接（WAL 下读已提交的快照）。

``aiosqlite`` 的一条连接只在一个线程里工作，并发的事务必须排队：写连接配一把
``asyncio.Lock``，事务从进入到退出一直持有它（所以同一个任务里不能嵌套开事务，会自己等自己）。
事务外的读走只读连接，读不到写事务没提交的改动。
"""

from __future__ import annotations

import asyncio
from contextlib import asynccontextmanager
from typing import TYPE_CHECKING

import aiosqlite

from server.kernel.storage.migrations.runner import apply_sqlite

if TYPE_CHECKING:
    from collections.abc import AsyncIterator
    from pathlib import Path


class SqliteDb:
    """一个库文件的两条连接与写锁。"""

    def __init__(self, writer: aiosqlite.Connection, reader: aiosqlite.Connection) -> None:
        """记下两条已配置好的连接。"""
        self.writer = writer
        self.reader = reader
        self.lock = asyncio.Lock()

    @classmethod
    async def open(cls, path: Path) -> SqliteDb:
        """打开（必要时新建）库文件并迁到最新；所有连接都是手动事务（autocommit 模式）。"""
        writer = await aiosqlite.connect(path, isolation_level=None)
        try:
            await writer.execute("PRAGMA journal_mode=WAL")
            await writer.execute("PRAGMA busy_timeout=10000")
            await writer.execute("PRAGMA synchronous=NORMAL")
            await apply_sqlite(writer, ["core"])
            reader = await aiosqlite.connect(path, isolation_level=None)
        except BaseException:
            await writer.close()
            raise
        await reader.execute("PRAGMA busy_timeout=10000")
        await reader.execute("PRAGMA query_only=ON")
        return cls(writer, reader)

    async def close(self) -> None:
        """关闭两条连接。"""
        await self.reader.close()
        await self.writer.close()

    @asynccontextmanager
    async def write(self) -> AsyncIterator[aiosqlite.Connection]:
        """取写锁并开 ``BEGIN IMMEDIATE`` 事务；正常退出提交，异常回滚。"""
        async with self.lock:
            await self.begin()
            try:
                yield self.writer
            except BaseException:
                await self.rollback()
                raise
            await self.writer.execute("COMMIT")

    async def begin(self) -> None:
        """在写连接上开一个立即写事务（调用方须已持有锁）。"""
        await self.writer.execute("BEGIN IMMEDIATE")

    async def rollback(self) -> None:
        """回滚写连接上进行中的事务；没有事务则什么都不做。"""
        if self.writer.in_transaction:
            await asyncio.shield(self.writer.execute("ROLLBACK"))
