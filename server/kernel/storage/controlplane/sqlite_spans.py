"""SQLite 的 span 存储（单人自托管）：与内存、Postgres 实现共用 ``apply_batch``，行为一致。

每次写入是一个 ``BEGIN IMMEDIATE`` 写事务：读本人的 trace 头，读本批涉及的 span 与 span 总数，
应用后整行写回（等价于 Postgres 的先锁 trace 行）。JSON 列存 ``model_dump_json()`` 文本，
读回用 ``model_validate_json``，损坏的 JSON 直接报错。

时间列（``created_at``、``started_at``）存 UTC 纪元秒（REAL）只用来排序、分页与清理；带时区的原值
在 ``record`` 里，读回从 JSON 还原。游标里的时间经同一个 ``datetime.timestamp()`` 换算后比较。
"""

from __future__ import annotations

import json
from typing import TYPE_CHECKING

from server.kernel.errors import ConflictError, NotFoundError
from server.kernel.telemetry.tracing.apply import apply_batch
from server.kernel.telemetry.tracing.models import (
    DEFAULT_SOURCE,
    TERMINAL_STATES,
    SpanRecord,
    TraceRecord,
    TraceView,
)
from server.kernel.telemetry.tracing.store import (
    PAGE_DEFAULT,
    TracePage,
    check_limit,
    decode_cursor,
    encode_cursor,
)

if TYPE_CHECKING:
    import sqlite3
    from collections.abc import Sequence
    from datetime import datetime

    from server.kernel.storage.sqlite.connection import ActiveTx, SqliteDb
    from server.kernel.telemetry.tracing.models import SpanFact, TraceOrigin, TraceOwner


class SqliteSpanStore:
    """与控制面共用一个库文件；上限由构造参数注入（与 Postgres 控制面一样用默认值）。"""

    def __init__(self, db: SqliteDb, *, max_spans_per_trace: int = 2048,
                 max_attempts_per_span: int = 64) -> None:
        """记下库连接与上限。"""
        self._db = db
        self._max_spans = max_spans_per_trace
        self._max_attempts = max_attempts_per_span

    async def open_trace(self, owner: TraceOwner, *, trace_id: str, origin: TraceOrigin,
                         title: str, at: datetime) -> TraceRecord:
        """幂等建 trace；标识被其他归属占用时报冲突，不泄露对方信息。"""
        record = TraceRecord(trace_id=trace_id, owner=owner, origin=origin, title=title,
                             created_at=at, updated_at=at)
        async with self._db.write() as tx:
            await tx.execute(
                "INSERT INTO xp_trace (tenant_id, trace_id, user_id, created_at, record) "
                "VALUES (?, ?, ?, ?, ?) ON CONFLICT DO NOTHING",
                (owner.tenant_id, trace_id, owner.user_id, at.timestamp(),
                 record.model_dump_json()))
            cursor = await tx.execute(
                "SELECT tenant_id, user_id, record FROM xp_trace WHERE trace_id = ?", (trace_id,))
            row = await cursor.fetchone()
        if row is None or (row["tenant_id"], row["user_id"]) != (owner.tenant_id, owner.user_id):
            raise ConflictError("trace 标识已被占用")
        return TraceRecord.model_validate_json(row["record"])

    async def apply(self, owner: TraceOwner, trace_id: str, facts: Sequence[SpanFact], *,
                    source: str = DEFAULT_SOURCE, max_spans: int | None = None,
                    max_attempts: int | None = None) -> TraceRecord:
        """在写事务里应用本批事实，变化的 span 逐个 upsert。"""
        async with self._db.write() as tx:
            record = await self._owned(tx, owner, trace_id)
            ids = json.dumps(sorted({fact.span_id for fact in facts}))
            cursor = await tx.execute(
                "SELECT record FROM xp_trace_span WHERE tenant_id = ? AND trace_id = ? "
                "AND span_id IN (SELECT value FROM json_each(?))",
                (owner.tenant_id, trace_id, ids))
            known = {span.span_id: span for span in map(_span, await cursor.fetchall())}
            cursor = await tx.execute(
                "SELECT count(*) FROM xp_trace_span WHERE tenant_id = ? AND trace_id = ?",
                (owner.tenant_id, trace_id))
            count = (await cursor.fetchone() or (0,))[0]
            result = apply_batch(
                record, known, int(count), facts, source=source,
                max_spans=max_spans or self._max_spans,
                max_attempts=max_attempts or self._max_attempts)
            for span in result.changed.values():
                await _upsert_span(tx, owner, trace_id, span)
            await _save(tx, result.record)
            return result.record

    async def mark_incomplete(self, owner: TraceOwner, trace_id: str) -> TraceRecord:
        """显式标不完整。"""
        async with self._db.write() as tx:
            record = (await self._owned(tx, owner, trace_id)).model_copy(
                update={"incomplete": True})
            await _save(tx, record)
            return record

    async def get(self, owner: TraceOwner, trace_id: str) -> TraceView:
        """返回快照；span 按开始时间与标识排序。一条语句读完，保证头与 span 是同一个快照。"""
        rows = list(await self._db.reader.execute_fetchall(
            "SELECT t.record AS trace, s.record AS span FROM xp_trace t "
            "LEFT JOIN xp_trace_span s ON s.tenant_id = t.tenant_id AND s.trace_id = t.trace_id "
            "WHERE t.tenant_id = ? AND t.user_id = ? AND t.trace_id = ? "
            "ORDER BY s.started_at, s.span_id", (owner.tenant_id, owner.user_id, trace_id)))
        if not rows:
            raise NotFoundError("trace 不存在")
        spans = tuple(SpanRecord.model_validate_json(r["span"]) for r in rows
                      if r["span"] is not None)
        return TraceView(trace=TraceRecord.model_validate_json(rows[0]["trace"]), spans=spans)

    async def list(self, owner: TraceOwner, *, active: bool | None = None,
                   cursor: str | None = None, limit: int = PAGE_DEFAULT) -> TracePage:
        """按创建时间倒序；总数在过滤后、分页前计算。"""
        check_limit(limit)
        flag = None if active is None else int(active)
        where = "tenant_id = ? AND user_id = ? AND (? IS NULL OR active = ?)"
        args: list[object] = [owner.tenant_id, owner.user_id, flag, flag]
        page_where = where
        if cursor is not None:
            stamp, after_id = decode_cursor(cursor)
            page_where += " AND (created_at, trace_id) < (?, ?)"
            args += [stamp.timestamp(), after_id]
        # 总数与本页在同一条语句里（同一个读快照）；c 恒有一行，页为空时 record 为 NULL
        rows = list(await self._db.reader.execute_fetchall(
            f"SELECT t.record AS record, c.total AS total FROM "  # noqa: S608
            f"(SELECT count(*) AS total FROM xp_trace WHERE {where}) c LEFT JOIN "
            f"(SELECT record, created_at, trace_id FROM xp_trace WHERE {page_where} "
            "ORDER BY created_at DESC, trace_id DESC LIMIT ?) t ON 1 = 1 "
            "ORDER BY t.created_at DESC, t.trace_id DESC",
            [*args[:4], *args, limit + 1]))
        total = int(rows[0]["total"])
        rows = [r for r in rows if r["record"] is not None]
        items = tuple(TraceRecord.model_validate_json(r["record"]) for r in rows[:limit])
        next_cursor = None
        if len(rows) > limit:
            next_cursor = encode_cursor(items[-1].created_at, items[-1].trace_id)
        return TracePage(items=items, next_cursor=next_cursor, total=total)

    async def purge(self, tenant_id: str, *, before: datetime, batch: int = 500) -> int:
        """按批删除过期 trace 及其 span，返回删除条数。"""
        async with self._db.write() as tx:
            cursor = await tx.execute(
                "SELECT trace_id FROM xp_trace WHERE tenant_id = ? AND created_at < ? "
                "ORDER BY created_at LIMIT ?", (tenant_id, before.timestamp(), batch))
            ids = json.dumps([r["trace_id"] for r in await cursor.fetchall()])
            # plane_db 开着 foreign_keys=ON，删 trace 本会级联删 span；仍显式先删，与 Postgres 实现一致，
            # 也不依赖连接上的 PRAGMA
            await tx.execute(
                "DELETE FROM xp_trace_span WHERE tenant_id = ? "
                "AND trace_id IN (SELECT value FROM json_each(?))", (tenant_id, ids))
            deleted = await tx.execute(
                "DELETE FROM xp_trace WHERE tenant_id = ? "
                "AND trace_id IN (SELECT value FROM json_each(?))", (tenant_id, ids))
            return deleted.rowcount

    @staticmethod
    async def _owned(tx: ActiveTx, owner: TraceOwner, trace_id: str) -> TraceRecord:
        """读本人的 trace 头（写事务已独占写）；不存在与不属于本人同样报 NotFound。"""
        cursor = await tx.execute(
            "SELECT record FROM xp_trace WHERE tenant_id = ? AND user_id = ? AND trace_id = ?",
            (owner.tenant_id, owner.user_id, trace_id))
        row = await cursor.fetchone()
        if row is None:
            raise NotFoundError("trace 不存在")
        return TraceRecord.model_validate_json(row["record"])


def _span(row: sqlite3.Row) -> SpanRecord:
    """数据库行转 span；损坏的 JSON 直接报错，不降级成空。"""
    return SpanRecord.model_validate_json(row["record"])


async def _upsert_span(tx: ActiveTx, owner: TraceOwner, trace_id: str, span: SpanRecord) -> None:
    """整行写回一个 span。"""
    await tx.execute(
        "INSERT INTO xp_trace_span (tenant_id, trace_id, span_id, started_at, terminal, record) "
        "VALUES (?, ?, ?, ?, ?, ?) ON CONFLICT (tenant_id, trace_id, span_id) DO UPDATE SET "
        "terminal = excluded.terminal, record = excluded.record",
        (owner.tenant_id, trace_id, span.span_id, span.started_at.timestamp(),
         int(span.state in TERMINAL_STATES), span.model_dump_json()))


async def _save(tx: ActiveTx, record: TraceRecord) -> None:
    """写回 trace 头，并按 span 实际状态刷新 active 列。"""
    await tx.execute(
        "UPDATE xp_trace SET record = ?, active = EXISTS("
        "SELECT 1 FROM xp_trace_span s WHERE s.tenant_id = ? AND s.trace_id = ? AND s.terminal = 0) "
        "WHERE tenant_id = ? AND trace_id = ?",
        (record.model_dump_json(), record.owner.tenant_id, record.trace_id,
         record.owner.tenant_id, record.trace_id))


__all__ = ["SqliteSpanStore"]
