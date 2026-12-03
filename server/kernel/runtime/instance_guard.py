"""单实例持有权：Postgres 控制面用专用连接上的会话级咨询锁，数据目录（内存、SQLite）用文件锁。

第一版只支持单实例（两个实例会把对方正在跑的派工当成干到一半重新排队）：平台启动时最先拿它，
拿不到抛 ``InstanceLockHeld`` 拒绝启动；第一版的组合根在平台启动之后才运行。
"""
from __future__ import annotations

import asyncio
import fcntl
import hashlib
from typing import TYPE_CHECKING, BinaryIO, Protocol

from server.kernel.errors import ConflictError

if TYPE_CHECKING:
    from collections.abc import Awaitable, Callable
    from pathlib import Path

    import asyncpg


LOCK_KEEPALIVES: dict[str, str] = {
    "tcp_keepalives_idle": "30", "tcp_keepalives_interval": "10", "tcp_keepalives_count": "3"}
"""锁连接的服务端 TCP 保活（秒、秒、次）：持锁的宿主机断电或断网时，服务端约一分钟内探测到对端
已死、结束那个会话，会话级咨询锁随之释放，别的实例才拿得到。不用 ``idle_session_timeout``：
持锁连接平时就是空闲的，设了反而会把活着的持有者踢掉。走 Unix 套接字时这几项不起作用（同机不会
出现「对端死了连接还在」）。"""

_HOLDER_SQL = """
SELECT a.pid FROM pg_locks l JOIN pg_stat_activity a ON a.pid = l.pid
WHERE l.locktype = 'advisory' AND l.granted AND l.objsubid = 1
  AND l.database = (SELECT oid FROM pg_database WHERE datname = current_database())
  AND ((l.classid::bigint << 32) | l.objid::bigint) = $1
"""
"""找出拿着这把咨询锁（bigint 键拆成 classid 高 32 位、objid 低 32 位）的会话 pid。"""


class InstanceLockHeld(ConflictError):
    """同一数据目录或同一控制面库上已有一个实例拿着单实例锁：本实例拒绝启动。"""


class InstanceGuard(Protocol):
    """在启动后台工作前获取、关闭所有工作后释放的所有权。"""

    on_lost: Callable[[], None] | None

    @property
    def lost(self) -> bool:
        """持有权是否意外丢失。"""
        ...

    async def acquire(self) -> None:
        """拒绝同一运行域的第二个实例。"""
        ...

    async def close(self) -> None:
        """幂等释放持有权。"""
        ...


class FileInstanceGuard:
    """仅约束同一数据目录的本机试用实例。"""

    lost = False

    def __init__(self, directory: Path) -> None:
        """锁文件留在数据目录，不保存凭据。"""
        self._directory = directory
        self._file: BinaryIO | None = None
        self.on_lost: Callable[[], None] | None = None

    def _acquire(self) -> None:
        """执行文件系统操作，不阻塞事件循环。"""
        self._directory.mkdir(parents=True, exist_ok=True)
        path = self._directory / "instance.lock"
        handle = path.open("a+b")
        try:
            # 非阻塞排他锁：锁随打开的文件走，进程退出（含被杀）时由操作系统释放
            fcntl.flock(handle.fileno(), fcntl.LOCK_EX | fcntl.LOCK_NB)
        except BlockingIOError as exc:
            handle.close()
            raise InstanceLockHeld(
                f"数据目录 {self._directory} 已有一个玄圃实例在运行（锁文件 {path}）；"
                "第一版只支持单实例，先停掉那个实例再启动") from exc
        self._file = handle

    async def acquire(self) -> None:
        """同一个守卫重复启动不重复占用文件句柄。"""
        if self._file is None:
            work = asyncio.create_task(asyncio.to_thread(self._acquire))
            try:
                await asyncio.shield(work)
            except asyncio.CancelledError:
                # 文件操作不能在线程中被取消；等它结束后回收句柄再传播取消。
                while not work.done():
                    try:
                        await asyncio.shield(work)
                    except asyncio.CancelledError:
                        continue
                try:
                    work.result()
                finally:
                    await self.close()
                raise

    async def close(self) -> None:
        """关闭句柄即释放锁，保留稳定锁文件路径。"""
        handle, self._file = self._file, None
        if handle is not None:
            handle.close()


class PostgresInstanceGuard:
    """不占用业务连接池，数据库锁连接终止即拒绝新工作。"""

    def __init__(self, connect: Callable[[], Awaitable[asyncpg.Connection]], scope: str) -> None:
        """连接工厂由装配入口注入，scope 指向控制面命名空间。"""
        self._connect = connect
        self._scope = scope
        self._connection: asyncpg.Connection | None = None
        self._closing = False
        self._lost = False
        self.on_lost: Callable[[], None] | None = None

    @property
    def lost(self) -> bool:
        """显式丢锁标记不能被自动重连清除。"""
        return self._lost

    def _terminated(self, connection: object) -> None:
        """连接终止回调同步关闭接收闸门，清理可异步执行。"""
        if not self._closing and connection is self._connection:
            self._lost = True
            if self.on_lost is not None:
                self.on_lost()

    async def acquire(self) -> None:
        """按数据库与命名空间竞争会话级咨询锁。"""
        if self.lost or self._closing:
            raise ConflictError("单实例守卫已关闭或持有权已丢失，必须重新创建并启动")
        if self._connection is not None:
            return
        connection = await self._connect()
        try:
            # 先设保活再拿锁：拿到锁的那一刻起，宿主机死掉就能被服务端探测到
            for name, value in LOCK_KEEPALIVES.items():
                await connection.execute("SELECT set_config($1, $2, false)", name, value)
            database = await connection.fetchval("SELECT current_database()")
            digest = hashlib.sha256(f"xuanpu:instance:{database}:{self._scope}".encode()).digest()
            key = int.from_bytes(digest[:8], "big", signed=True)
            if not await connection.fetchval("SELECT pg_try_advisory_lock($1)", key):
                raise await self._held(connection, database, key)
            self._connection = connection
            connection.add_termination_listener(self._terminated)
        except BaseException:
            await connection.close()
            raise

    async def _held(self, connection: asyncpg.Connection, database: str,
                    key: int) -> InstanceLockHeld:
        """拼「已有实例在跑」的错误：点出持锁会话的 pid，只报库名与命名空间，不带连接串里的凭据。"""
        pids = [row["pid"] for row in await connection.fetch(_HOLDER_SQL, key)]
        # 查不到（持有者恰好刚退出）就照实说没查到，不编一个 pid
        holder = f"持锁会话 pid {'、'.join(map(str, pids))}" if pids else "持锁会话已查不到"
        return InstanceLockHeld(
            f"控制面数据库 {database}（命名空间 {self._scope}）已有一个玄圃实例在运行"
            f"（{holder}）；第一版只支持单实例，先停掉那个实例再启动；确认那台主机已经死了的，"
            "可以在库里 pg_terminate_backend 那个 pid")

    async def close(self) -> None:
        """正常关闭不触发异常丢锁；关闭专用连接释放会话锁。"""
        self._closing = True
        connection, self._connection = self._connection, None
        if connection is not None:
            await connection.close()
