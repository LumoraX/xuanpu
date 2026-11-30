"""SQLite 的转写全局元数据索引（单人自托管）：只存元数据指针，不存正文。

语义逐条照 ``PostgresTranscriptIndexStore``。``created_at`` 列存 UTC 纪元秒只用来排序，
完整记录（带时区的时间）在 ``record`` 的 JSON 里，读回从 JSON 还原。
"""

from __future__ import annotations

from typing import TYPE_CHECKING

from server.kernel.errors import NotFoundError
from server.kernel.telemetry.transcripts.models import TranscriptIndexRecord

if TYPE_CHECKING:
    import sqlite3
    from collections.abc import Iterable
    from datetime import datetime

    from server.kernel.storage.sqlite.connection import SqliteDb


def _records(rows: Iterable[sqlite3.Row]) -> tuple[TranscriptIndexRecord, ...]:
    """行 → 索引记录；损坏的 JSON 直接报错。"""
    return tuple(TranscriptIndexRecord.model_validate_json(r["record"]) for r in rows)


class SqliteTranscriptIndexStore:
    """SQLite 转写索引存储。"""

    def __init__(self, db: SqliteDb) -> None:
        """记下库连接（读走 ``db.reader``，写经 ``db.write()``）。"""
        self._db = db

    async def upsert(self, record: TranscriptIndexRecord) -> TranscriptIndexRecord:
        """幂等插入或更新索引行（冲突时只更新状态与记录，创建时间不变）。"""
        async with self._db.write() as tx:
            await tx.execute(
                "INSERT INTO xp_transcript_index (tenant_id, span_id, trace_id, user_id, kind, "
                "node_id, status, created_at, record) VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?) "
                "ON CONFLICT (tenant_id, span_id) DO UPDATE SET "
                "status = excluded.status, record = excluded.record",
                (record.tenant_id, record.span_id, record.trace_id, record.user_id, record.kind,
                 record.node_id, record.status, record.created_at.timestamp(),
                 record.model_dump_json()))
        return record

    async def get(self, tenant_id: str, span_id: str) -> TranscriptIndexRecord:
        """按租户与 span 读取索引；没有抛 ``NotFoundError``。"""
        rows = await self._db.reader.execute_fetchall(
            "SELECT record FROM xp_transcript_index WHERE tenant_id = ? AND span_id = ?",
            (tenant_id, span_id))
        found = _records(rows)
        if not found:
            raise NotFoundError("Transcript 索引不存在")
        return found[0]

    async def list_for_trace(self, tenant_id: str, trace_id: str, *,
                             user_id: str | None = None) -> tuple[TranscriptIndexRecord, ...]:
        """按 trace 列出 span 索引，按创建时间升序。"""
        rows = await self._db.reader.execute_fetchall(
            "SELECT record FROM xp_transcript_index WHERE tenant_id = ? AND trace_id = ? "
            "AND (? IS NULL OR user_id = ?) ORDER BY created_at, span_id",
            (tenant_id, trace_id, user_id, user_id))
        return _records(rows)

    async def list_failed(self, tenant_id: str, *, user_id: str | None = None,
                          limit: int = 20) -> tuple[TranscriptIndexRecord, ...]:
        """列出近期失败或中止的记录，按创建时间倒序。"""
        rows = await self._db.reader.execute_fetchall(
            "SELECT record FROM xp_transcript_index WHERE tenant_id = ? "
            "AND status IN ('failed', 'cancelled') AND (? IS NULL OR user_id = ?) "
            "ORDER BY created_at DESC, span_id DESC LIMIT ?",
            (tenant_id, user_id, user_id, limit))
        return _records(rows)

    async def mark_archived(self, tenant_id: str, span_id: str, *, compact_object_key: str,
                            full_object_key: str, archived_at: datetime) -> TranscriptIndexRecord:
        """在一个写事务里回填归档对象键与归档时间。"""
        async with self._db.write() as tx:
            cursor = await tx.execute(
                "SELECT record FROM xp_transcript_index WHERE tenant_id = ? AND span_id = ?",
                (tenant_id, span_id))
            row = await cursor.fetchone()
            if row is None:
                raise NotFoundError("Transcript 索引不存在")
            updated = TranscriptIndexRecord.model_validate_json(row["record"]).model_copy(update={
                "compact_object_key": compact_object_key,
                "full_object_key": full_object_key,
                "archived_at": archived_at,
            })
            await tx.execute(
                "UPDATE xp_transcript_index SET record = ? WHERE tenant_id = ? AND span_id = ?",
                (updated.model_dump_json(), tenant_id, span_id))
        return updated

    async def erase_tenant(self, tenant_id: str) -> None:
        """删掉一个租户的全部索引。"""
        async with self._db.write() as tx:
            await tx.execute("DELETE FROM xp_transcript_index WHERE tenant_id = ?", (tenant_id,))


__all__ = ["SqliteTranscriptIndexStore"]
