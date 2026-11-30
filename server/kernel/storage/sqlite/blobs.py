"""SQLite 实现配套的二进制对象存储：文件落在 ``blob_dir/<owner_id>/<sha256(key)>``，原 key 记在库里。

文件名是 key 的 sha256 十六进制，所以不同的 key 一定是不同的文件：大小写不敏感的文件系统上
``Report`` 与 ``report`` 不会互相覆盖，``a`` 与 ``a/b`` 也不会一个当文件一个当目录。
``key`` 来自调用方，仍当作不可信：含 ``..``、绝对路径、空段、NUL 一律拒绝（纵深防御），并且解析
后必须仍在该主人的目录里。文件先写临时文件再原子替换；磁盘 IO 放线程里做，不堵事件循环。
元数据行在写入时若当前任务已开着事务，就跟着那个事务提交或回滚（文件本身不在事务里）。
"""

from __future__ import annotations

import asyncio
import hashlib
import os
from pathlib import Path, PurePosixPath
from typing import TYPE_CHECKING

from ulid import ULID

from server.kernel.storage.ports import BlobRef, NotFound
from server.kernel.storage.sqlite.documents import dump_label

if TYPE_CHECKING:
    from server.kernel.scope import Label, Scope
    from server.kernel.storage.sqlite.connection import SqliteDb


def blob_path(blob_dir: Path, owner_id: str, key: str) -> Path:
    """某主人某 key 的文件路径（平铺的哈希文件名）；key 不合规或解析后跑出主人目录就抛 ``ValueError``。"""
    if "/" in owner_id or "\\" in owner_id or owner_id in {"", ".", ".."}:
        raise ValueError(f"主人 id {owner_id!r} 不能用作目录名")
    pure = PurePosixPath(key)
    bad = (not key or "\0" in key or "\\" in key or pure.is_absolute()
           or any(part in {"", ".", ".."} for part in key.split("/")))
    if bad:
        raise ValueError(f"对象 key {key!r} 不合规：不能为空、绝对路径或含 .. 与空段")
    owner_dir = (blob_dir / owner_id).resolve()
    target = (owner_dir / hashlib.sha256(key.encode("utf-8")).hexdigest()).resolve()
    if not target.is_relative_to(owner_dir):
        raise ValueError(f"对象 key {key!r} 指到了主人目录之外")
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

    async def put(self, scope: Scope, key: str, data: bytes, *, content_type: str,
                  label: Label) -> BlobRef:
        """存一个对象；同一主人同名覆盖。"""
        path = blob_path(self._dir, scope.owner_id, key)
        await asyncio.to_thread(_write_atomic, path, self._dir / ".tmp", bytes(data))
        async with self._db.write() as conn:
            await conn.execute(
                "INSERT INTO xp_blobs (owner_id, key, size, content_type, label) "
                "VALUES (?, ?, ?, ?, ?) ON CONFLICT (owner_id, key) DO UPDATE SET "
                "size = excluded.size, content_type = excluded.content_type, "
                "label = excluded.label",
                (scope.owner_id, key, len(data), content_type, dump_label(label)))
        return BlobRef(key, len(data), content_type)

    async def get(self, scope: Scope, ref: BlobRef) -> bytes:
        """读一个对象；不存在抛 NotFound。"""
        path = blob_path(self._dir, scope.owner_id, ref.key)
        try:
            return await asyncio.to_thread(path.read_bytes)
        except (FileNotFoundError, IsADirectoryError, NotADirectoryError) as exc:
            raise NotFound(f"对象 {ref.key} 不存在") from exc

    async def delete(self, scope: Scope, ref: BlobRef) -> None:
        """删一个对象；不存在抛 NotFound。"""
        path = blob_path(self._dir, scope.owner_id, ref.key)
        try:
            await asyncio.to_thread(path.unlink)
        except (FileNotFoundError, IsADirectoryError, NotADirectoryError) as exc:
            raise NotFound(f"对象 {ref.key} 不存在") from exc
        async with self._db.write() as conn:
            await conn.execute("DELETE FROM xp_blobs WHERE owner_id = ? AND key = ?",
                               (scope.owner_id, ref.key))
