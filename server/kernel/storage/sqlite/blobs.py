"""SQLite 实现配套的二进制对象存储：元数据在库里（真相），字节在 ``blob_dir/<owner_id>/<文件名>``。

每次 ``put`` 写出一个全新的文件（文件名是新的 ULID），行 ``xp_blobs(owner_id, key, file, ...)``
指向它。读以元数据为准：没有行就是 ``NotFound``，即使目录里有文件。事务里（含事务派生的子任务）
的 ``put`` / ``delete`` 属于该事务：

- ``put``：新文件先写好再改元数据，所以已提交的行永远指向存在的文件；提交后清理被取代的旧文件，
  回滚时删掉新文件；
- ``delete``：只删元数据行，提交后才删文件，回滚则文件与行都原样。

改元数据的语句一旦可能入队，文件的去留就只由「语句是否执行成功」与「事务提交还是回滚」决定
（``enqueue_with_cleanup``），调用方被取消或吞掉取消都不提前删文件：并入事务的写被取消时，
已入队的语句仍会随事务提交，提前删就会让已提交的行指向不存在的文件。

崩溃窗口：库已提交、旧文件还没清理（或回滚前新文件还没清理）时进程退出，会留下无人引用的孤儿
文件，只占磁盘，不影响读写；已提交的行从不指向不存在的文件。事务外的调用自带一个小事务。

``key`` 来自调用方，仍当作不可信：含 ``..``、绝对路径、空段、NUL 一律拒绝（纵深防御）。文件名与
key 无关，所以大小写不敏感的文件系统上 ``Report`` 与 ``report``、``a`` 与 ``a/b`` 互不干扰。
磁盘 IO 放线程里做，不堵事件循环。
"""

from __future__ import annotations

import asyncio
import logging
import os
from pathlib import Path, PurePosixPath
from typing import TYPE_CHECKING

from ulid import ULID

from server.kernel.storage.ports import BlobRef, NotFound
from server.kernel.storage.sqlite.documents import dump_label

if TYPE_CHECKING:
    from collections.abc import Awaitable, Callable, Sequence

    import aiosqlite

    from server.kernel.scope import Label, Scope
    from server.kernel.storage.sqlite.connection import ActiveTx, SqliteDb

    Action = Callable[[], Awaitable[None]]

logger = logging.getLogger(__name__)

_READ_RETRIES = 3


def check_key(owner_id: str, key: str) -> None:
    """主人 id 与 key 必须能安全当路径用；不合就抛 ``ValueError``。"""
    if "/" in owner_id or "\\" in owner_id or owner_id in {"", ".", ".."}:
        raise ValueError(f"主人 id {owner_id!r} 不能用作目录名")
    pure = PurePosixPath(key)
    bad = (not key or "\0" in key or "\\" in key or pure.is_absolute()
           or any(part in {"", ".", ".."} for part in key.split("/")))
    if bad:
        raise ValueError(f"对象 key {key!r} 不合规：不能为空、绝对路径或含 .. 与空段")


def blob_file(blob_dir: Path, owner_id: str, name: str) -> Path:
    """某主人目录下某个对象文件的路径；解析后跑出主人目录就抛 ``ValueError``。"""
    owner_dir = (blob_dir / owner_id).resolve()
    target = (owner_dir / name).resolve()
    if not target.is_relative_to(owner_dir) or target == owner_dir:
        raise ValueError(f"对象文件名 {name!r} 指到了主人目录之外")
    return target


def _write_atomic(path: Path, tmp_dir: Path, data: bytes) -> None:
    """先写临时文件再原子替换到位。"""
    path.parent.mkdir(parents=True, exist_ok=True)
    tmp_dir.mkdir(parents=True, exist_ok=True)
    tmp = tmp_dir / str(ULID())
    try:
        tmp.write_bytes(data)
        os.replace(tmp, path)
    finally:
        tmp.unlink(missing_ok=True)


def enqueue_with_cleanup(tx: ActiveTx, sql: str, params: Sequence[object], *,
                         if_applied: Action | None, if_dropped: Action | None,
                         ) -> asyncio.Task[aiosqlite.Cursor]:
    """把一条改对象元数据的语句交给事务执行，文件善后交给「语句结局 + 事务结局」决定。

    先同步登记提交后、回滚后两个动作，再建任务把语句入队，中间没有 ``await``。之后不论调用方
    是否被取消、是否吞掉了取消，语句执行成功且事务提交才跑 ``if_applied``，其余情况（语句失败、
    没来得及入队、事务回滚）跑 ``if_dropped``；调用方不得再自行删文件。事务已结束时登记就抛
    ``RuntimeError``，什么都没登记、语句也不入队。返回语句的任务，调用方 ``shield`` 着等它。
    """
    stmt: list[asyncio.Task[aiosqlite.Cursor]] = []

    async def applied() -> bool:
        """等语句落定（提交前已入队，很快），返回它是否执行成功。"""
        await asyncio.gather(stmt[0], return_exceptions=True)
        return not stmt[0].cancelled() and stmt[0].exception() is None

    async def after_commit() -> None:
        """提交后：语句成功则 ``if_applied``，否则 ``if_dropped``。"""
        action = if_applied if await applied() else if_dropped
        if action is not None:
            await action()

    async def after_rollback() -> None:
        """回滚后：语句不论成败都作废，跑 ``if_dropped``。"""
        await applied()
        if if_dropped is not None:
            await if_dropped()

    tx.add_commit(after_commit)  # 两次登记都只同步检查事务开着，要么都登记上、要么都没有
    tx.add_rollback(after_rollback)
    stmt.append(asyncio.create_task(tx.execute(sql, params)))
    return stmt[0]


class SqliteBlobs:
    """``Storage.blobs``。"""

    def __init__(self, db: SqliteDb, blob_dir: Path) -> None:
        """记下连接与对象根目录。"""
        self._db = db
        self._dir = blob_dir

    def _remover(self, owner_id: str, name: str) -> Callable[[], Awaitable[None]]:
        """造一个「删这个对象文件」的善后动作（文件已不在也行）。"""
        path = blob_file(self._dir, owner_id, name)

        async def remove() -> None:
            """删文件。"""
            await asyncio.to_thread(path.unlink, True)

        return remove

    async def put(self, scope: Scope, key: str, data: bytes, *, content_type: str,
                  label: Label) -> BlobRef:
        """存一个对象；同一主人同名覆盖。属于当前事务时随事务提交或回滚。"""
        owner = scope.owner_id
        check_key(owner, key)
        self._db.check_owner(owner)
        name = str(ULID())
        await asyncio.to_thread(_write_atomic, blob_file(self._dir, owner, name),
                                self._dir / ".tmp", bytes(data))
        discard_new = self._remover(owner, name)
        registered = False
        try:
            async with self._db.write() as tx:
                cur = await tx.execute(
                    "SELECT file FROM xp_blobs WHERE owner_id = ? AND key = ?", (owner, key))
                old = await cur.fetchone()
                stmt = enqueue_with_cleanup(
                    tx,
                    "INSERT INTO xp_blobs (owner_id, key, file, size, content_type, label) "
                    "VALUES (?, ?, ?, ?, ?, ?) ON CONFLICT (owner_id, key) DO UPDATE SET "
                    "file = excluded.file, size = excluded.size, "
                    "content_type = excluded.content_type, label = excluded.label",
                    (owner, key, name, len(data), content_type, dump_label(label)),
                    if_applied=self._remover(owner, old[0]) if old is not None else None,
                    if_dropped=discard_new)
                registered = True  # 从此新文件的去留只由语句与事务的结局决定，这里不再动它
                await asyncio.shield(stmt)
        except BaseException:
            if not registered:  # 善后没登记上（事务没开成、已结束或查旧行失败）：新文件无人引用
                await asyncio.shield(discard_new())
            raise
        return BlobRef(key, len(data), content_type)

    async def get(self, scope: Scope, ref: BlobRef) -> bytes:
        """读一个对象（以元数据为准）；没有元数据行抛 NotFound。"""
        owner = scope.owner_id
        check_key(owner, ref.key)
        tx = self._db.current_tx()
        for _ in range(_READ_RETRIES):
            sql = "SELECT file FROM xp_blobs WHERE owner_id = ? AND key = ?"
            cur = await (tx.execute(sql, (owner, ref.key)) if tx is not None
                         else self._db.reader.execute(sql, (owner, ref.key)))
            row = await cur.fetchone()
            if row is None:
                raise NotFound(f"对象 {ref.key} 不存在")
            try:
                return await asyncio.to_thread(blob_file(self._dir, owner, row[0]).read_bytes)
            except FileNotFoundError:
                continue  # 读行与读文件之间被并发覆盖并清掉旧文件：重读一次行
        logger.error("对象 %s 的元数据指向的文件不存在（主人 %s）", ref.key, owner)
        raise NotFound(f"对象 {ref.key} 的文件丢失")

    async def delete(self, scope: Scope, ref: BlobRef) -> None:
        """删一个对象；不存在抛 NotFound。文件在提交后才删，回滚则原样保留。"""
        owner = scope.owner_id
        check_key(owner, ref.key)
        self._db.check_owner(owner)
        async with self._db.write() as tx:
            cur = await tx.execute(
                "SELECT file FROM xp_blobs WHERE owner_id = ? AND key = ?", (owner, ref.key))
            row = await cur.fetchone()
            if row is None:
                raise NotFound(f"对象 {ref.key} 不存在")
            stmt = enqueue_with_cleanup(
                tx, "DELETE FROM xp_blobs WHERE owner_id = ? AND key = ?", (owner, ref.key),
                if_applied=self._remover(owner, row[0]), if_dropped=None)
            await asyncio.shield(stmt)
