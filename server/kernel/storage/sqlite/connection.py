"""SQLite 连接：一条写连接（串行）加一条只读连接（WAL 下读已提交的快照）。

``aiosqlite`` 的一条连接只在一个线程里工作，并发的事务必须排队：写连接配一把
``asyncio.Lock``，事务从进入到退出一直持有它。事务用 ``ContextVar`` 登记（``db.active``）：
事务里派生的子任务继承上下文，所以它们写索引、对象元数据时直接用这条已开的事务（跟着提交或
回滚）；无关的任务上下文里没有它，照常排队等锁。同一上下文再开第二个事务立刻抛
``RuntimeError``，不支持嵌套，也绝不挂起。事务外的读走只读连接，读不到写事务没提交的改动。

事务带「提交后」「回滚后」两组善后动作（``ActiveTx``），对象文件的清理挂在上面。

取消的处理：``BEGIN IMMEDIATE`` 用「不等待加锁、短间隔重试」的方式取得（写连接的
``busy_timeout`` 为 0），所以任何时刻被取消都不会留下半开的事务；``COMMIT`` 一旦发出就被
保护到完成（要么提交成功、要么报错回滚），取消在提交完成之后才重新抛出，此时提交回调照常触发。
"""

from __future__ import annotations

import asyncio
import logging
import sqlite3
from contextlib import asynccontextmanager
from contextvars import ContextVar
from typing import TYPE_CHECKING

import aiosqlite

from server.kernel.storage.migrations.runner import apply_sqlite

if TYPE_CHECKING:
    from collections.abc import AsyncIterator, Awaitable, Callable, Sequence
    from pathlib import Path

logger = logging.getLogger(__name__)

_BEGIN_DEADLINE = 10.0
"""取写事务最多等多少秒（外部进程占着写锁时）。"""
_BEGIN_RETRY = 0.01


_TX_ENDED = "事务已结束：不能再经它读写（在事务里派生的任务不能活得比事务还长）"


class ActiveTx:
    """一个进行中的写事务：写连接，加提交后与回滚后的善后动作。

    并入事务的任务只能经 ``execute`` 与 ``add_*`` 用它：每次先看事务是否还开着，已结束就抛
    ``RuntimeError``，绝不在没持锁的共享写连接上执行（那会落进别人的事务或自己提交）。
    检查与入队之间没有 ``await``，所以通过检查的语句一定排在事务的 ``COMMIT`` 之前。
    """

    def __init__(self, conn: aiosqlite.Connection, owner_id: str | None = None) -> None:
        """记下写连接与事务主人（单次写的小事务没有固定主人，为 None）。"""
        self.conn = conn
        self.owner_id = owner_id
        self.is_open = False
        self.on_commit: list[Callable[[], Awaitable[None]]] = []
        self.on_rollback: list[Callable[[], Awaitable[None]]] = []

    def check_open(self) -> None:
        """事务已结束就抛 ``RuntimeError``。"""
        if not self.is_open:
            raise RuntimeError(_TX_ENDED)

    async def execute(self, sql: str, params: Sequence[object] = ()) -> aiosqlite.Cursor:
        """在事务里执行一条语句；事务已结束抛 ``RuntimeError``。"""
        self.check_open()
        return await self.conn.execute(sql, params)

    def add_commit(self, action: Callable[[], Awaitable[None]]) -> None:
        """登记提交后的善后动作；事务已结束抛 ``RuntimeError``。"""
        self.check_open()
        self.on_commit.append(action)

    def add_rollback(self, action: Callable[[], Awaitable[None]]) -> None:
        """登记回滚后的善后动作；事务已结束抛 ``RuntimeError``。"""
        self.check_open()
        self.on_rollback.append(action)

    async def finish(self, committed: bool) -> None:
        """跑善后动作；单个动作出错只记日志（善后是清理文件，不应让已定的提交失败）。

        遍历的是登记表的副本：动作执行期间有 ``await``，登记表不应在遍历中被改动影响。
        善后期间被取消：照样把剩下的动作跑完，最后再重抛取消。
        """
        actions = list(self.on_commit if committed else self.on_rollback)
        cancelled = False
        for action in actions:
            try:
                await action()
            except asyncio.CancelledError:
                cancelled = True
            except Exception:
                logger.exception("事务善后动作出错（committed=%s）", committed)
        if cancelled:
            raise asyncio.CancelledError


class SqliteDb:
    """一个库文件的两条连接与写锁。"""

    def __init__(self, writer: aiosqlite.Connection, reader: aiosqlite.Connection) -> None:
        """记下两条已配置好的连接。"""
        self.writer = writer
        self.reader = reader
        self.lock = asyncio.Lock()
        self.active: ContextVar[ActiveTx | None] = ContextVar("xp_sqlite_tx", default=None)
        """当前上下文（含它派生的子任务）里的写事务。"""

    @classmethod
    async def open(cls, path: Path, *, migration_sets: Sequence[str] = ("core",)) -> SqliteDb:
        """打开（必要时新建）库文件，把 ``migration_sets`` 里的集合按顺序迁到最新；
        所有连接都是手动事务（autocommit 模式）。``core`` 必须在里面（核心表在它里面）。"""
        if "core" not in migration_sets:
            raise ValueError("SQLite 核心存储的迁移集合里必须有 core")
        writer = await aiosqlite.connect(path, isolation_level=None)
        try:
            await writer.execute("PRAGMA journal_mode=WAL")
            await writer.execute("PRAGMA busy_timeout=10000")
            await writer.execute("PRAGMA synchronous=NORMAL")
            await apply_sqlite(writer, migration_sets)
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

    def check_owner(self, owner_id: str) -> None:
        """当前上下文有事务且主人不同就抛 ``ValueError``（与文档写入一致）。"""
        tx = self.current_tx()
        if tx is not None and tx.owner_id is not None and tx.owner_id != owner_id:
            raise ValueError("作用域与事务的主人不符：事务开给谁，就只能写谁的数据")

    def current_tx(self) -> ActiveTx | None:
        """当前上下文里仍开着的写事务；没有或已结束返回 None。"""
        tx = self.active.get()
        return tx if tx is not None and tx.is_open else None

    @asynccontextmanager
    async def write(self) -> AsyncIterator[ActiveTx]:
        """做一次写。

        当前上下文已有写事务时直接用它（不另开、不提交，跟着事务走）；否则取锁、开事务，
        正常退出提交，异常回滚，并跑善后动作。
        """
        existing = self.current_tx()
        if existing is not None:
            yield existing
            return
        async with self.lock:
            await self.begin()
            tx = ActiveTx(self.writer)
            tx.is_open = True
            committed = cancelled = False
            try:
                yield tx
                tx.is_open = False
                cancelled = await self.commit()
                committed = True
            except BaseException:
                tx.is_open = False
                await self.rollback()
                raise
            finally:
                await tx.finish(committed)
        if cancelled:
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
