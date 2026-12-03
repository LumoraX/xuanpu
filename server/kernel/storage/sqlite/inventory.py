"""SQLite 版 ``OwnerInventory``：列出一位主人的集合、索引条目与对象，清掉事件（导出与注销用）。

读走只读连接（已提交的快照）；清事件走写连接，与别的写事务一样排队取锁。
"""

from __future__ import annotations

from typing import TYPE_CHECKING

from server.kernel.storage.ports import BlobRef, StoredBlob
from server.kernel.storage.sqlite.documents import load_label

if TYPE_CHECKING:
    from server.kernel.scope import Scope
    from server.kernel.storage.sqlite.connection import SqliteDb


async def collections(db: SqliteDb, scope: Scope) -> list[str]:
    """有文档的集合，升序（SQLite 的 TEXT 默认按字节比较，即码位序）。"""
    cur = await db.reader.execute(
        "SELECT DISTINCT collection FROM xp_documents WHERE owner_id = ? ORDER BY collection",
        (scope.owner_id,))
    return [row[0] for row in await cur.fetchall()]


async def index_entries(db: SqliteDb, scope: Scope) -> list[tuple[str, str]]:
    """全部索引条目（命名空间，id），升序。"""
    cur = await db.reader.execute(
        "SELECT namespace, id FROM xp_text_docs WHERE owner_id = ? ORDER BY namespace, id",
        (scope.owner_id,))
    return [(row[0], row[1]) for row in await cur.fetchall()]


async def stored_blobs(db: SqliteDb, scope: Scope) -> list[StoredBlob]:
    """全部对象，按 key 升序。"""
    cur = await db.reader.execute(
        "SELECT key, size, content_type, label FROM xp_blobs WHERE owner_id = ? ORDER BY key",
        (scope.owner_id,))
    return [StoredBlob(BlobRef(row[0], row[1], row[2]), load_label(row[3]))
            for row in await cur.fetchall()]


async def erase_events(db: SqliteDb, scope: Scope) -> None:
    """一个写事务里删掉这位主人的全部事件与序号。"""
    db.check_owner(scope.owner_id)
    async with db.write() as tx:
        await tx.execute("DELETE FROM xp_events WHERE owner_id = ?", (scope.owner_id,))
        await tx.execute("DELETE FROM xp_event_seq WHERE owner_id = ?", (scope.owner_id,))
