"""SQLite 实现配套的二进制对象存储：元数据在库里（真相），字节在 ``blob_dir/<owner_id>/<文件名>``。

每次 ``put`` 写出一个全新的文件（文件名是新的 ULID），行 ``xp_blobs(owner_id, key, file, ...)``
指向它。读以元数据为准：没有行就是 ``NotFound``，即使目录里有文件。事务里（含事务派生的子任务）
的 ``put`` / ``delete`` 属于该事务：

- ``put``：新文件先写好再改元数据，所以已提交的行永远指向存在的文件；提交后清理被取代的旧文件，
  回滚时删掉新文件；
- ``delete``：只删元数据行，提交后才删文件，回滚则文件与行都原样。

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
    from collections.abc import Awaitable, Callable

    from server.kernel.scope import Label, Scope
    from server.kernel.storage.sqlite.connection import ActiveTx, SqliteDb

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
        remove_old: Callable[[], Awaitable[None]] | None = None
        joined: ActiveTx | None = None
        committed = False

        async def mark_committed() -> None:
            """事务提交了：新文件已被元数据引用，不能再清。"""
            nonlocal committed
            committed = True

        try:
            async with self._db.write() as tx:
                joined = tx
                tx.add_rollback(discard_new)
                cur = await tx.execute(
                    "SELECT file FROM xp_blobs WHERE owner_id = ? AND key = ?", (owner, key))
                old = await cur.fetchone()
                if old is not None:  # 登记与下面的写之间没有 await：登记上了，写就一定排在提交前
                    remove_old = self._remover(owner, old[0])
                    tx.add_commit(remove_old)
                tx.add_commit(mark_committed)  # 与写之间没有 await：登记了才算「这次写随事务提交」
                await tx.execute(
                    "INSERT INTO xp_blobs (owner_id, key, file, size, content_type, label) "
                    "VALUES (?, ?, ?, ?, ?, ?) ON CONFLICT (owner_id, key) DO UPDATE SET "
                    "file = excluded.file, size = excluded.size, "
                    "content_type = excluded.content_type, label = excluded.label",
                    (owner, key, name, len(data), content_type, dump_label(label)))
        except BaseException:
            if joined is not None and not committed:
                joined.discard(mark_committed)  # 写没成：别让事务的提交误标成「已提交」
                if remove_old is not None:
                    joined.discard(remove_old)  # 写没成：旧文件仍被引用，不能因提交而删
            if not committed:  # 事务没提交成：新文件无人引用，立刻清掉（回滚路径上已清过也无妨）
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
            remove = self._remover(owner, row[0])
            tx.add_commit(remove)  # 登记与下面的删之间没有 await
            try:
                await tx.execute("DELETE FROM xp_blobs WHERE owner_id = ? AND key = ?",
                                 (owner, ref.key))
            except BaseException:
                tx.discard(remove)
                raise
