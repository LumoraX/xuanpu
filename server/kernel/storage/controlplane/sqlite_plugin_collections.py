"""SQLite 的插件零 DDL 扩展集合后端（单人自托管，``is_shared = True``，与 Postgres 版一致）。

语义逐条照 ``PostgresPluginCollectionBackend``：乐观锁版本、单集合 1000 条上限、按更新时间倒序。
写事务是 ``BEGIN IMMEDIATE``，读改写之间没有别的写者。
"""

from __future__ import annotations

import json
from typing import TYPE_CHECKING, Any

from server.kernel.errors import ConflictError, InvalidRequestError, NotFoundError
from server.kernel.plugins.models import PluginCollectionItem

if TYPE_CHECKING:
    import sqlite3

    from server.kernel.storage.sqlite.connection import SqliteDb

_MAX_ITEMS_PER_COLLECTION = 1000
_KEY = "tenant_id = ? AND plugin_id = ? AND user_id = ? AND collection = ?"
_COLUMNS = "tenant_id, plugin_id, user_id, collection, record_id, version, data, created_at, updated_at"


def _item(row: sqlite3.Row) -> PluginCollectionItem:
    """行 → 记录：``data`` 是 JSON 文本。"""
    fields = dict(row)
    fields["data"] = json.loads(fields["data"])
    return PluginCollectionItem(**fields)


class SqlitePluginCollectionBackend:
    """SQLite 插件集合后端。"""

    is_shared = True

    def __init__(self, db: SqliteDb) -> None:
        """记下库连接（读走 ``db.reader``，写经 ``db.write()``）。"""
        self._db = db

    async def list_items(self, tenant_id: str, plugin_id: str, user_id: str, collection: str, *,
                         limit: int = 100) -> list[PluginCollectionItem]:
        """列出同集合记录（按更新时间倒序，条数夹在 1..1000）。"""
        bounded = max(1, min(limit, _MAX_ITEMS_PER_COLLECTION))
        rows = await self._db.reader.execute_fetchall(
            f"SELECT {_COLUMNS} FROM xp_plugin_collection WHERE {_KEY} "  # noqa: S608
            "ORDER BY updated_at DESC LIMIT ?",
            (tenant_id, plugin_id, user_id, collection, bounded))
        return [_item(row) for row in rows]

    async def get_item(self, tenant_id: str, plugin_id: str, user_id: str, collection: str,
                       record_id: str) -> PluginCollectionItem:
        """按主键取单条记录；不存在抛 ``NotFoundError``。"""
        rows = list(await self._db.reader.execute_fetchall(
            f"SELECT {_COLUMNS} FROM xp_plugin_collection WHERE {_KEY} AND record_id = ?",  # noqa: S608
            (tenant_id, plugin_id, user_id, collection, record_id)))
        if not rows:
            raise NotFoundError("插件集合记录不存在")
        return _item(rows[0])

    async def put_item(self, *, tenant_id: str, plugin_id: str, user_id: str, collection: str,
                       record_id: str, data: dict[str, Any], expected_version: int | None,
                       now: float) -> PluginCollectionItem:
        """在一个写事务里新建或按乐观锁更新；版本冲突抛 ``ConflictError``。"""
        payload = json.dumps(data, ensure_ascii=False)
        key = (tenant_id, plugin_id, user_id, collection)
        async with self._db.write() as tx:
            cursor = await tx.execute(
                f"SELECT version, created_at FROM xp_plugin_collection WHERE {_KEY} "  # noqa: S608
                "AND record_id = ?", (*key, record_id))
            existing = await cursor.fetchone()
            if existing is not None:
                current = int(existing["version"])
                if expected_version is not None and current != expected_version:
                    raise ConflictError(
                        f"插件记录版本冲突（期望 {expected_version}，当前 {current}）")
                await tx.execute(
                    "UPDATE xp_plugin_collection SET version = ?, data = ?, updated_at = ? "
                    f"WHERE {_KEY} AND record_id = ?",  # noqa: S608
                    (current + 1, payload, now, *key, record_id))
                return _built(key, record_id, data, current + 1,
                              float(existing["created_at"]), now)
            if expected_version is not None:
                raise NotFoundError("要更新的插件集合记录不存在")
            cursor = await tx.execute(
                f"SELECT COUNT(*) FROM xp_plugin_collection WHERE {_KEY}", key)  # noqa: S608
            count = (await cursor.fetchone() or (0,))[0]
            if int(count) >= _MAX_ITEMS_PER_COLLECTION:
                raise InvalidRequestError(
                    f"单个插件集合最多保存 {_MAX_ITEMS_PER_COLLECTION} 条记录")
            await tx.execute(
                f"INSERT INTO xp_plugin_collection ({_COLUMNS}) "  # noqa: S608
                "VALUES (?, ?, ?, ?, ?, 1, ?, ?, ?)",
                (*key, record_id, payload, now, now))
            return _built(key, record_id, data, 1, now, now)

    async def delete_item(self, tenant_id: str, plugin_id: str, user_id: str, collection: str,
                          record_id: str) -> bool:
        """按主键删除单条记录；不存在抛 ``NotFoundError``。"""
        async with self._db.write() as tx:
            cursor = await tx.execute(
                f"DELETE FROM xp_plugin_collection WHERE {_KEY} AND record_id = ?",  # noqa: S608
                (tenant_id, plugin_id, user_id, collection, record_id))
            if cursor.rowcount != 1:
                raise NotFoundError("插件集合记录不存在")
        return True

    async def erase_tenant(self, tenant_id: str) -> None:
        """删掉一个租户的全部记录。"""
        async with self._db.write() as tx:
            await tx.execute("DELETE FROM xp_plugin_collection WHERE tenant_id = ?", (tenant_id,))


def _built(key: tuple[str, str, str, str], record_id: str, data: dict[str, Any], version: int,
           created_at: float, updated_at: float) -> PluginCollectionItem:
    """用写入的值拼出返回的记录。"""
    tenant_id, plugin_id, user_id, collection = key
    return PluginCollectionItem(
        record_id=record_id, tenant_id=tenant_id, user_id=user_id, plugin_id=plugin_id,
        collection=collection, data=dict(data), version=version, created_at=created_at,
        updated_at=updated_at)


__all__ = ["SqlitePluginCollectionBackend"]
