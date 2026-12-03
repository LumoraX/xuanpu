"""Postgres 的连接与事务：每个事务一条池里的连接，开头声明主人，行级安全按它放行。

每个事务（``unit_of_work``、事务外单次的索引与对象写、事务外的读）都是从池里取一条连接，
``BEGIN`` 之后第一句 ``SELECT set_config('xp.owner_id', $1, true)``：只在本事务内有效，
提交或回滚后自动失效，连接回到池里不带走主人。表上开着并 ``FORCE`` 行级安全，策略是
``owner_id = current_setting('xp.owner_id', true)``；每条语句另外显式带 ``owner_id = $n``
（纵深防御）。

写事务用 READ COMMITTED 加乐观的 ``WHERE version = $n``（见 ``documents.py``）。事务用
``ContextVar`` 登记（``db.active``）：事务里派生的子任务继承上下文，它们写索引、对象元数据时直接
用这条已开的事务；同一上下文再开 ``unit_of_work`` 立刻抛 ``RuntimeError``（不支持嵌套）。

一条 asyncpg 连接同一时刻只能跑一条语句，而并入事务的子任务可能并发地发语句，所以事务上的语句
经 ``PgTx.submit`` 排队：每条语句是一个任务，在事务的语句锁下执行；调用方 ``shield`` 着等它，
被取消时也等它跑完（语句很短）再重抛取消——Postgres 里一条被中途取消的语句会让整个事务中止。
``submit`` 先同步检查事务还开着（``is_open``）再建任务，中间没有 ``await``；结束事务时先在
语句锁下置 ``ended``，所以排在结束之后才拿到锁的语句一律抛 ``RuntimeError("事务已结束…")``，
绝不在已还回池里的连接上执行。

事务里任何一条语句在库里失败，Postgres 都会把事务标为中止，之后 ``COMMIT`` 只会悄悄回滚：
``PgTx`` 记下 ``failed``，提交时直接回滚并抛错，而不是假装提交成功；``COMMIT`` 返回的状态不是
``COMMIT`` 也当失败。失败原因是串行化失败（40001）或死锁（40P01）时，语句与提交都报
``VersionConflict``（约定 12：冲突时整个事务回滚、抛版本冲突），其余报 ``RuntimeError``。

事务带「提交后」「回滚后」两组善后动作（``on_commit`` / ``on_rollback``），对象文件的清理挂在上面。

从池里取连接一律带超时（``acquire_timeout``）：池满了、连接都被占着时，等满时限就抛
``PoolTimeout``，说清是连接池不够用，而不是一直挂着。
"""

from __future__ import annotations

import asyncio
import logging
from contextlib import asynccontextmanager
from contextvars import ContextVar
from typing import TYPE_CHECKING, Any, Literal, TypeVar

from server.kernel.errors import PlatformError
from server.kernel.storage.ports import VersionConflict
from server.kernel.storage.postgres.sql import check_params

if TYPE_CHECKING:
    from collections.abc import AsyncIterator, Awaitable, Callable

    import asyncpg
    from taifeng_stores import SqlNamespace

logger = logging.getLogger(__name__)

T = TypeVar("T")
Method = Literal["fetch", "fetchrow", "fetchval", "execute", "executemany"]

TX_ENDED = "事务已结束：不能再经它读写（在事务里派生的任务不能活得比事务还长）"
TX_FAILED = "事务里有语句在库里执行失败，Postgres 已把事务标为中止，只能回滚"
SET_OWNER = "SELECT set_config('xp.owner_id', $1, true)"
CONFLICT_SQLSTATES = frozenset({"40001", "40P01"})
"""串行化失败与死锁：并发事务互相冲突，按约定 12 报 ``VersionConflict``（整个事务回滚）。"""

DEFAULT_ACQUIRE_TIMEOUT = 10.0
"""从池里取连接最多等几秒（配置 ``v1.core.pool_acquire_timeout_seconds`` 的缺省）。"""


class PoolTimeout(PlatformError):  # noqa: N818 —— 与存储端口的 NotFound 同一种命名
    """连接池在时限内没有空闲连接：池太小，或有事务占着连接不放。"""

    code = "storage_pool_timeout"
    status = 503


def as_conflict(exc: BaseException) -> BaseException:
    """库报的串行化失败或死锁换成 ``VersionConflict``（原错误挂在 ``__cause__``）；其余原样返回。"""
    sqlstate = getattr(exc, "sqlstate", None)
    if sqlstate in CONFLICT_SQLSTATES:
        return VersionConflict(f"并发事务冲突（SQLSTATE {sqlstate}），事务已回滚")
    return exc


async def settle[R](task: asyncio.Task[R]) -> R:
    """等一个语句任务落定并返回结果；调用方被取消时也先等它跑完，再重抛取消。"""
    try:
        return await asyncio.shield(task)
    except asyncio.CancelledError:
        await asyncio.gather(task, return_exceptions=True)
        raise


class Tables:
    """核心集合的表名（带 schema 与前缀、已加引号）。"""

    def __init__(self, namespace: SqlNamespace) -> None:
        """按命名空间算出各表名。"""
        self.documents = namespace.table("documents")
        self.events = namespace.table("events")
        self.event_seq = namespace.table("event_seq")
        self.text_docs = namespace.table("text_docs")
        self.blobs = namespace.table("blobs")
        self.owner_ids = namespace.table("owner_ids")
        """``owners()`` 用的安全定义函数（不受行级安全约束，只返回主人 id）。"""


class PgTx:
    """一个进行中的事务：连接、主人、语句锁，加提交后与回滚后的善后动作。"""

    def __init__(self, conn: Any, owner_id: str) -> None:
        """记下连接与事务主人（行级安全按它放行）。"""
        self.conn = conn
        self.owner_id = owner_id
        self.is_open = False
        """还接受新语句。"""
        self.ended = False
        """已经（或正在）提交或回滚；在语句锁下置位。"""
        self.failed = False
        self.conflict = False
        """``failed`` 的原因是并发冲突（串行化失败或死锁）：提交时报 ``VersionConflict``。"""
        self.lock = asyncio.Lock()
        self.on_commit: list[Callable[[], Awaitable[None]]] = []
        self.on_rollback: list[Callable[[], Awaitable[None]]] = []

    def check_open(self) -> None:
        """事务已结束就抛 ``RuntimeError``。"""
        if not self.is_open:
            raise RuntimeError(TX_ENDED)

    def submit(self, method: Method, sql: str, *args: Any) -> asyncio.Task[Any]:
        """把一条语句排进事务，返回它的任务；事务已结束或参数含 NUL 时立刻抛错、不入队。"""
        self.check_open()
        check_params(args)
        return asyncio.create_task(self._run(method, sql, args))

    async def _run(self, method: Method, sql: str, args: tuple[Any, ...]) -> Any:
        """在语句锁下执行；拿到锁时事务已结束或已中止就抛错，不碰连接。"""
        async with self.lock:
            if self.ended:
                raise RuntimeError(TX_ENDED)
            if self.failed:
                raise self.failure()
            try:
                return await getattr(self.conn, method)(sql, *args)
            except BaseException as exc:
                self.failed = True  # 语句在库里失败（或被打断），事务已中止
                mapped = as_conflict(exc)
                self.conflict = mapped is not exc
                if mapped is exc:
                    raise
                raise mapped from exc

    def failure(self) -> Exception:
        """事务已中止时该抛的错：并发冲突报 ``VersionConflict``，其余报 ``RuntimeError``。"""
        if self.conflict:
            return VersionConflict("事务里有语句因并发冲突失败，事务已中止，只能回滚")
        return RuntimeError(TX_FAILED)

    async def fetch(self, sql: str, *args: Any) -> list[Any]:
        """在事务里查多行。"""
        rows: list[Any] = await settle(self.submit("fetch", sql, *args))
        return rows

    async def fetchrow(self, sql: str, *args: Any) -> Any:
        """在事务里查一行（没有时为 None）。"""
        return await settle(self.submit("fetchrow", sql, *args))

    async def fetchval(self, sql: str, *args: Any) -> Any:
        """在事务里查一个值（没有行时为 None）。"""
        return await settle(self.submit("fetchval", sql, *args))

    async def execute(self, sql: str, *args: Any) -> str:
        """在事务里执行一条语句，返回状态串。"""
        status: str = await settle(self.submit("execute", sql, *args))
        return status

    def add_commit(self, action: Callable[[], Awaitable[None]]) -> None:
        """登记提交后的善后动作；事务已结束抛 ``RuntimeError``。"""
        self.check_open()
        self.on_commit.append(action)

    def add_rollback(self, action: Callable[[], Awaitable[None]]) -> None:
        """登记回滚后的善后动作；事务已结束抛 ``RuntimeError``。"""
        self.check_open()
        self.on_rollback.append(action)

    async def begin(self) -> None:
        """开事务并声明主人（这时还没有别人能往事务里排语句，直接用连接），然后开门收语句。"""
        await self.conn.execute("BEGIN ISOLATION LEVEL READ COMMITTED")
        await self.conn.execute(SET_OWNER, self.owner_id)
        self.is_open = True

    async def end(self, commit: bool,
                  before_commit: Callable[[Any], Awaitable[T]] | None = None) -> T | None:
        """在语句锁下结束事务：提交（先跑 ``before_commit(conn)``）或回滚；提交失败则回滚再抛。

        先置 ``is_open = False`` 不再收新语句（``close_tx`` 已同步置过），拿到锁后置 ``ended``：
        排在结束动作之后才拿到锁的语句随后抛 ``RuntimeError``，不碰连接。返回 ``before_commit``
        的结果。
        """
        self.is_open = False
        async with self.lock:
            self.ended = True
            if not commit:
                await self.rollback()
                return None
            try:
                if self.failed:
                    raise self.failure()
                result = await before_commit(self.conn) if before_commit is not None else None
                status = await self.conn.execute("COMMIT")
                if status != "COMMIT":  # 中止的事务上 COMMIT 返回 ROLLBACK，不报错
                    raise RuntimeError(f"提交没有生效（库返回 {status}）")
            except BaseException as exc:
                await self._rollback_after_failure()
                mapped = as_conflict(exc)  # 写事件、分配 seq 或提交时的死锁同样是冲突
                if mapped is exc:
                    raise
                raise mapped from exc
            return result

    async def _rollback_after_failure(self) -> None:
        """提交前后出错时回滚；回滚本身也失败时记日志，让原来的错误照常抛出（连接交给池清理）。"""
        try:
            await self.rollback()
        except Exception:
            logger.exception("事务出错后回滚也失败；连接还回池里时由池清理")

    async def rollback(self) -> None:
        """回滚连接上进行中的事务；没有事务则什么都不做。"""
        if self.conn.is_in_transaction():
            await self.conn.execute("ROLLBACK")

    async def finish(self, committed: bool) -> None:
        """跑善后动作；单个动作出错只记日志（善后是清理文件，不应让已定的提交失败）。

        遍历的是登记表的副本；善后期间被取消：照样把剩下的动作跑完，最后再重抛取消。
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


class PgDb:
    """一个连接池、核心表名与当前上下文里的事务。"""

    def __init__(self, pool: asyncpg.Pool, namespace: SqlNamespace, *,
                 acquire_timeout: float = DEFAULT_ACQUIRE_TIMEOUT) -> None:
        """记下连接池、命名空间与取连接的时限（秒，必须为正）。"""
        if acquire_timeout <= 0:
            raise ValueError("取连接的时限必须是正数")
        self.pool = pool
        self.acquire_timeout = acquire_timeout
        self.tables = Tables(namespace)
        self.active: ContextVar[PgTx | None] = ContextVar("xp_pg_tx", default=None)
        """当前上下文（含它派生的子任务）里的事务。"""

    def current_tx(self) -> PgTx | None:
        """当前上下文里仍开着的 ``unit_of_work`` 事务；没有或已结束返回 None。

        只有 ``unit_of_work`` 登记进 ``active``；事务外单次写的小事务不登记。
        """
        tx = self.active.get()
        return tx if tx is not None and tx.is_open else None

    def check_owner(self, owner_id: str) -> None:
        """当前上下文有事务且主人不同就抛 ``ValueError``（与文档写入一致）。"""
        tx = self.current_tx()
        if tx is not None and tx.owner_id != owner_id:
            raise ValueError("作用域与事务的主人不符：事务开给谁，就只能写谁的数据")

    async def acquire(self) -> Any:
        """从池里取一条连接；时限内取不到抛 ``PoolTimeout``。用完由调用方 ``pool.release``。"""
        try:
            return await self.pool.acquire(timeout=self.acquire_timeout)
        except TimeoutError as exc:
            raise PoolTimeout(f"连接池在 {self.acquire_timeout:g} 秒内没有空闲连接：池的上限要大于"
                              "同时开着的事务数（事务里另取连接读还要多一条），或有事务占着连接不放"
                              ) from exc

    @asynccontextmanager
    async def connection(self) -> AsyncIterator[Any]:
        """取一条连接（带时限），退出时还回池里。"""
        conn = await self.acquire()
        try:
            yield conn
        finally:
            await self.pool.release(conn)

    async def open_tx(self, owner_id: str) -> PgTx:
        """从池里取一条连接、开事务、声明主人；任何一步失败或被取消都把连接还回池里。"""
        conn = await self.acquire()
        tx = PgTx(conn, owner_id)
        try:
            await settle(asyncio.create_task(tx.begin()))
        except BaseException:
            await asyncio.shield(self._release(tx))
            raise
        return tx

    async def close_tx(self, tx: PgTx, commit: bool,
                       before_commit: Callable[[Any], Awaitable[T]] | None = None,
                       ) -> tuple[T | None, bool]:
        """结束事务并把连接还回池里；返回（``before_commit`` 的结果，结束期间是否被取消）。

        结束动作被保护到完成：调用方被取消时等它落定，提交成功就返回「被取消」让调用方善后后
        再重抛，提交失败就抛出失败原因。
        """
        tx.is_open = False  # 同步关门：从此 submit 立刻抛错，不会排到结束动作之后
        task = asyncio.create_task(tx.end(commit, before_commit))
        cancelled = False
        try:
            try:
                result = await asyncio.shield(task)
            except asyncio.CancelledError:
                await asyncio.gather(task, return_exceptions=True)
                failure = task.exception() if not task.cancelled() else None
                if failure is not None:
                    raise failure
                result, cancelled = task.result(), True
        finally:
            await asyncio.shield(self._release(tx))
        return result, cancelled

    async def _release(self, tx: PgTx) -> None:
        """回滚残留的事务（开事务中途失败时才有）并把连接还回池里。"""
        tx.is_open = False
        try:
            await tx.rollback()
        finally:
            await self.pool.release(tx.conn)

    @asynccontextmanager
    async def write(self, owner_id: str) -> AsyncIterator[PgTx]:
        """做一次写（索引、对象元数据）。

        当前上下文已有事务时直接用它（不另开、不提交，跟着事务走）；否则开一个只为这次写的小事务，
        正常退出提交，异常回滚，并跑善后动作。
        """
        existing = self.current_tx()
        if existing is not None:
            yield existing
            return
        tx = await self.open_tx(owner_id)
        committed = cancelled = False
        try:
            try:
                yield tx
            except BaseException:
                await self.close_tx(tx, False)
                raise
            _, cancelled = await self.close_tx(tx, True)
            committed = True
        finally:
            await tx.finish(committed)
        if cancelled:
            raise asyncio.CancelledError

    @asynccontextmanager
    async def read(self, owner_id: str) -> AsyncIterator[Any]:
        """事务外的只读：取一条连接，开 REPEATABLE READ 只读事务（几条语句同一个快照）并声明主人。"""
        async with self.connection() as conn, conn.transaction(isolation="repeatable_read",
                                                               readonly=True):
            await conn.execute(SET_OWNER, owner_id)
            yield conn
