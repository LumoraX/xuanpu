"""Postgres 版 ``OwnerInventory``：列出一位主人的集合、索引条目与对象，清掉事件（导出与注销用）。

读与写都声明主人（``set_config('xp.owner_id', …)``），照样受行级安全约束，只碰得到这位主人的行。
"""

from __future__ import annotations

from typing import TYPE_CHECKING

from server.kernel.storage.ports import BlobRef, StoredBlob
from server.kernel.storage.postgres.documents import load_label

if TYPE_CHECKING:
    from server.kernel.scope import Scope
    from server.kernel.storage.postgres.connection import PgDb


async def collections(db: PgDb, scope: Scope) -> list[str]:
    """有文档的集合，升序（列是 ``COLLATE "C"``，即码位序）。"""
    async with db.read(scope.owner_id) as conn:
        rows = await conn.fetch(
            f"SELECT DISTINCT collection FROM {db.tables.documents} "  # noqa: S608
            "WHERE owner_id = $1 ORDER BY collection", scope.owner_id)
    return [row[0] for row in rows]


async def index_entries(db: PgDb, scope: Scope) -> list[tuple[str, str]]:
    """全部索引条目（命名空间，id），升序。"""
    async with db.read(scope.owner_id) as conn:
        rows = await conn.fetch(
            f"SELECT namespace, id FROM {db.tables.text_docs} "  # noqa: S608
            "WHERE owner_id = $1 ORDER BY namespace, id", scope.owner_id)
    return [(row[0], row[1]) for row in rows]


async def stored_blobs(db: PgDb, scope: Scope) -> list[StoredBlob]:
    """全部对象，按 key 升序。"""
    async with db.read(scope.owner_id) as conn:
        rows = await conn.fetch(
            f"SELECT key, size, content_type, label::text AS label "  # noqa: S608
            f"FROM {db.tables.blobs} WHERE owner_id = $1 ORDER BY key", scope.owner_id)
    return [StoredBlob(BlobRef(row["key"], row["size"], row["content_type"]),
                       load_label(row["label"])) for row in rows]


async def erase_events(db: PgDb, scope: Scope) -> None:
    """一个事务里删掉这位主人的全部事件与序号。"""
    db.check_owner(scope.owner_id)
    async with db.write(scope.owner_id) as tx:
        await tx.execute(f"DELETE FROM {db.tables.events} WHERE owner_id = $1",  # noqa: S608
                         scope.owner_id)
        await tx.execute(f"DELETE FROM {db.tables.event_seq} WHERE owner_id = $1",  # noqa: S608
                         scope.owner_id)
