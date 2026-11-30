"""SQLite 连接：一条写连接（串行）加一条只读连接（WAL 下读已提交的快照）。

``aiosqlite`` 的一条连接只在一个线程里工作，并发的事务必须排队：写连接配一把
``asyncio.Lock``，事务从进入到退出一直持有它，并记下持有它的任务（``owner_task``）。
同一个任务在事务里再写索引、对象元数据时直接用这条已开的事务（跟着它提交或回滚）；同一个任务
再开第二个事务则立刻抛 ``RuntimeError``，不支持嵌套，也绝不挂起。事务外的读走只读连接，
读不到写事务没提交的改动。

取消的处理：``BEGIN IMMEDIATE`` 用「不等待加锁、短间隔重试」的方式取得（写连接的
``busy_timeout`` 为 0），所以任何时刻被取消都不会留下半开的事务；``COMMIT`` 一旦发出就被
保护到完成（要么提交成功、要么报错回滚），取消在提交完成之后才重新抛出，此时提交回调照常触发。
"""

from __future__ import annotations

import asyncio
import sqlite3
from contextlib import asynccontextmanager
from typing import TYPE_CHECKING

import aiosqlite

from server.kernel.storage.migrations.runner import apply_sqlite

if TYPE_CHECKING:
    from collections.abc import AsyncIterator
    from pathlib import Path

_BEGIN_DEADLINE = 10.0
"""取写事务最多等多少秒（外部进程占着写锁时）。"""
_BEGIN_RETRY = 0.01


class SqliteDb:
    """一个库文件的两条连接与写锁。"""

    def __init__(self, writer: aiosqlite.Connection, reader: aiosqlite.Connection) -> None:
        """记下两条已配置好的连接。"""
        self.writer = writer
        self.reader = reader
        self.lock = asyncio.Lock()
        self.owner_task: asyncio.Task[object] | None = None
        """当前持有写事务的任务；没有事务时为 None。"""

    @classmethod
    async def open(cls, path: Path) -> SqliteDb:
        """打开（必要时新建）库文件并迁到最新；所有连接都是手动事务（autocommit 模式）。"""
        writer = await aiosqlite.connect(path, isolation_level=None)
        try:
            await writer.execute("PRAGMA journal_mode=WAL")
            await writer.execute("PRAGMA busy_timeout=10000")
            await writer.execute("PRAGMA synchronous=NORMAL")
            await apply_sqlite(writer, ["core"])
            await writer.execute("PRAGMA busy_timeout=0")  # 之后取写事务改用自己的重试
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

    def in_own_transaction(self) -> bool:
        """当前任务是否正持有写事务（此时可直接在写连接上做事，不能再取锁）。"""
        return self.owner_task is not None and self.owner_task is asyncio.current_task()

    @asynccontextmanager
    async def write(self) -> AsyncIterator[aiosqlite.Connection]:
        """做一次写。

        当前任务已有写事务时直接用它（不另开、不提交，跟着事务走）；否则取锁、开事务，
        正常退出提交，异常回滚。
        """
        if self.in_own_transaction():
            yield self.writer
            return
        async with self.lock:
            await self.begin()
            try:
                yield self.writer
            except BaseException:
                await self.rollback()
                raise
            if await self.commit():
                raise asyncio.CancelledError

    async def begin(self) -> None:
        """在写连接上开一个立即写事务（调用方须已持有锁）；任何时刻被取消都不留半开的事务。"""
        loop = asyncio.get_running_loop()
        deadline = loop.time() + _BEGIN_DEADLINE
        while True:
            attempt = asyncio.create_task(self.writer.execute("BEGIN IMMEDIATE"))
            try:
                await asyncio.shield(attempt)
                return
            except asyncio.CancelledError:
                await asyncio.gather(attempt, return_exceptions=True)  # 尝试很短，等它落定
                await self.rollback()
                raise
            except sqlite3.OperationalError as exc:
                if "locked" not in str(exc) and "busy" not in str(exc):
                    raise
                if loop.time() >= deadline:
                    raise
            await asyncio.sleep(_BEGIN_RETRY)

    async def commit(self) -> bool:
        """提交写连接上的事务并保护到完成；返回提交期间是否被取消（调用方善后后再抛）。"""
        task = asyncio.create_task(self.writer.execute("COMMIT"))
        try:
            await asyncio.shield(task)
        except asyncio.CancelledError:
            await asyncio.gather(task, return_exceptions=True)
            failure = task.exception()
            if failure is not None:
                await self.rollback()
                raise failure
            return True
        return False

    async def rollback(self) -> None:
        """回滚写连接上进行中的事务；没有事务则什么都不做。"""
        if self.writer.in_transaction:
            await asyncio.shield(self.writer.execute("ROLLBACK"))
