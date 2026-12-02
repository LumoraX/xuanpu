"""SQLite 控制面 A 层的用量与留痕（单人自托管）。

由 ``SqliteControlPlane`` 组合使用，语义与 ``PostgresAuditStore`` 相同：

- 用量累加是一条 ``INSERT … ON CONFLICT(tenant_id, day) DO UPDATE … RETURNING``，在 ``BEGIN IMMEDIATE``
  写事务里执行，并发累加不丢数。
- 留痕按 ``UNIQUE(tenant_id, stream, seq)`` 去重：冲突目标只写这一个约束（``ON CONFLICT (…) DO
  NOTHING``），别的约束（非空、JSON 校验）照常报错，不会像 ``INSERT OR IGNORE`` 那样把坏数据悄悄丢掉；
  返回实际写入的条数。
"""

from __future__ import annotations

import json
from typing import TYPE_CHECKING, Any

from server.kernel.storage.controlplane.models import AuditQuery, AuditRecord, UsageRecord

if TYPE_CHECKING:
    import sqlite3
    from collections.abc import Sequence

    from server.kernel.storage.sqlite.connection import SqliteDb

_USAGE_COLUMNS = "tenant_id, day, input_tokens, output_tokens, total_tokens, turns"
_AUDIT_COLUMNS = ("audit_id, tenant_id, source, kind, at, actor, session_id, stream, seq, data, "
                  "user_id")
_AUDIT_INSERT = (
    "INSERT INTO xp_audit (tenant_id, source, kind, at, actor, session_id, stream, seq, data, "
    "user_id) VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?) "
    "ON CONFLICT (tenant_id, stream, seq) DO NOTHING"
)
_AUDIT_QUERY = (
    f"SELECT {_AUDIT_COLUMNS} FROM xp_audit WHERE tenant_id = :tenant AND audit_id > :after "  # noqa: S608
    "AND (:session_id IS NULL OR session_id = :session_id) "
    "AND (:kind IS NULL OR kind = :kind) "
    "AND (:source IS NULL OR source = :source) "
    "AND (:since IS NULL OR at >= :since) "
    "AND (:until IS NULL OR at < :until) "
    "AND (:submission_id IS NULL OR json_extract(data, '$.submission_id') = :submission_id) "
    "AND (:user_id IS NULL OR user_id = :user_id) "
    "AND (:actor IS NULL OR actor = :actor) "
    "ORDER BY audit_id LIMIT :limit"
)


def _usage(row: sqlite3.Row) -> UsageRecord:
    """行 → 用量。"""
    return UsageRecord(**dict(row))


def _audit(row: sqlite3.Row) -> AuditRecord:
    """行 → 留痕记录：``data`` 是 JSON 文本。"""
    fields = dict(row)
    fields["data"] = json.loads(fields["data"])
    return AuditRecord(**fields)


class SqliteAuditStore:
    """用量与留痕的 SQLite 读写。"""

    def __init__(self, db: SqliteDb) -> None:
        """记下库连接（读走 ``db.reader``，写经 ``db.write()``）。"""
        self._db = db

    # --- 用量 ---

    async def add_usage(self, tenant_id: str, day: str, *, input_tokens: int,
                        output_tokens: int, total_tokens: int, turns: int) -> UsageRecord:
        """把一笔用量原子地累加到某一天，返回累加后的结果。"""
        async with self._db.write() as tx:
            cursor = await tx.execute(
                f"INSERT INTO xp_usage ({_USAGE_COLUMNS}) VALUES (?, ?, ?, ?, ?, ?) "  # noqa: S608
                "ON CONFLICT (tenant_id, day) DO UPDATE SET "
                "input_tokens = input_tokens + excluded.input_tokens, "
                "output_tokens = output_tokens + excluded.output_tokens, "
                "total_tokens = total_tokens + excluded.total_tokens, "
                f"turns = turns + excluded.turns RETURNING {_USAGE_COLUMNS}",
                (tenant_id, day, input_tokens, output_tokens, total_tokens, turns))
            rows = list(await cursor.fetchall())
        assert len(rows) == 1  # upsert 恰好返回一行
        return _usage(rows[0])

    async def get_usage(self, tenant_id: str, day: str) -> UsageRecord:
        """取某一天的用量；没有记录时各项为 0。"""
        rows = list(await self._db.reader.execute_fetchall(
            f"SELECT {_USAGE_COLUMNS} FROM xp_usage WHERE tenant_id = ? AND day = ?",  # noqa: S608
            (tenant_id, day)))
        return _usage(rows[0]) if rows else UsageRecord(tenant_id, day)

    async def list_usage(self, tenant_id: str, *, since: str, until: str) -> list[UsageRecord]:
        """列出一段日期（两端都含）内有记录的用量，按日期排序。"""
        rows = await self._db.reader.execute_fetchall(
            f"SELECT {_USAGE_COLUMNS} FROM xp_usage "  # noqa: S608
            "WHERE tenant_id = ? AND day >= ? AND day <= ? ORDER BY day",
            (tenant_id, since, until))
        return [_usage(row) for row in rows]

    # --- 留痕 ---

    async def append_audit(self, records: Sequence[AuditRecord]) -> int:
        """一个写事务里追加全部记录，返回实际写入的条数（重复的引擎事件不算）。"""
        if not records:
            return 0
        written = 0
        async with self._db.write() as tx:
            for record in records:
                cursor = await tx.execute(_AUDIT_INSERT, (
                    record.tenant_id, record.source, record.kind, record.at, record.actor,
                    record.session_id, record.stream, record.seq,
                    json.dumps(record.data, ensure_ascii=False, default=str), record.user_id))
                written += cursor.rowcount
        return written

    async def query_audit(self, tenant_id: str, query: AuditQuery) -> list[AuditRecord]:
        """按条件查留痕，按标识升序；``actor`` 条件不建索引（管理员排查用的低频查询）。"""
        params: dict[str, Any] = {
            "tenant": tenant_id, "after": query.after_id, "session_id": query.session_id,
            "kind": query.kind, "source": query.source, "since": query.since,
            "until": query.until, "submission_id": query.submission_id,
            "user_id": query.user_id, "actor": query.actor, "limit": query.limit,
        }
        rows = await self._db.reader.execute_fetchall(_AUDIT_QUERY, params)
        return [_audit(row) for row in rows]


__all__ = ["SqliteAuditStore"]
