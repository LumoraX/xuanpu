"""SQLite 的持久审批回执：写事务串行认领，结算与审计同事务（单人自托管）。

语义逐条照 ``PostgresReceiptStore``：整组认领先确认会话存在、清掉同组里被拒绝的旧记录，再看有没有
已认领的（有就按 ``replay_receipt`` 回放或报冲突），没有才整组写入。SQLite 的写事务是
``BEGIN IMMEDIATE``，同一时刻只有一个写者，等价于 Postgres 的会话行锁。
"""

from __future__ import annotations

import json
import secrets
from typing import TYPE_CHECKING, Any

from server.kernel.errors import NotFoundError
from server.kernel.gate.operation_receipts import (
    OperationReceipt,
    decision_fingerprint,
    replay_receipt,
)

if TYPE_CHECKING:
    from server.kernel.storage.controlplane.models import AuditRecord
    from server.kernel.storage.sqlite.connection import SqliteDb

_ID_LIST = "request_id IN (SELECT value FROM json_each(?))"
"""「请求标识在这个 JSON 数组里」：SQLite 没有数组参数，用 ``json_each`` 展开。"""


class SqliteReceiptStore:
    """数据库内原子认领，独立于审计消费延迟。"""

    is_shared = True

    def __init__(self, db: SqliteDb) -> None:
        """记下库连接（写经 ``db.write()``）。"""
        self._db = db

    async def claim(self, tenant: str, session: str, decisions: dict[str, Any], *,
                    at: float) -> OperationReceipt:
        """整组认领；已有记录时回放或报冲突，不留下半组记录。"""
        fingerprint = decision_fingerprint(decisions)
        ids = sorted(decisions)
        ids_json = json.dumps(ids)
        async with self._db.write() as tx:
            cursor = await tx.execute(
                "SELECT 1 FROM xp_session WHERE tenant_id = ? AND session_id = ?",
                (tenant, session))
            if await cursor.fetchone() is None:
                raise NotFoundError("会话不存在")
            # rejected 是内核证明未执行的记录，可与本次认领一起覆盖
            await tx.execute(
                f"DELETE FROM xp_operation_receipt WHERE tenant_id = ? AND session_id = ? "  # noqa: S608
                f"AND {_ID_LIST} AND state = 'rejected'", (tenant, session, ids_json))
            cursor = await tx.execute(
                "SELECT operation_id, fingerprint, state, submission_id FROM xp_operation_receipt "
                f"WHERE tenant_id = ? AND session_id = ? AND {_ID_LIST}",  # noqa: S608
                (tenant, session, ids_json))
            rows = await cursor.fetchall()
            if rows:
                prior = [OperationReceipt(r["operation_id"], r["fingerprint"], r["state"],
                                          r["submission_id"]) for r in rows]
                return replay_receipt(prior, fingerprint, len(ids))
            receipt = OperationReceipt("op_" + secrets.token_hex(16), fingerprint)
            for key in ids:
                await tx.execute(
                    "INSERT INTO xp_operation_receipt (tenant_id, session_id, request_id, "
                    "operation_id, fingerprint, state, created_at, updated_at) "
                    "VALUES (?, ?, ?, ?, ?, 'claimed', ?, ?)",
                    (tenant, session, key, receipt.operation_id, fingerprint, at, at))
            return receipt

    async def submitted(self, tenant: str, operation: str, submission: str, *,
                        at: float) -> None:
        """提交标识可以迟到，但不能回退已经核实的核销。"""
        async with self._db.write() as tx:
            await tx.execute(
                "UPDATE xp_operation_receipt SET submission_id = ?, updated_at = ?, "
                "state = CASE WHEN state = 'claimed' THEN 'submitted' ELSE state END "
                "WHERE tenant_id = ? AND operation_id = ?", (submission, at, tenant, operation))

    async def settle(self, tenant: str, operation: str, state: str, audit: AuditRecord | None,
                     *, at: float) -> None:
        """回执状态与追加审计在同一个写事务里：要么一起提交，要么一起回滚。"""
        async with self._db.write() as tx:
            cursor = await tx.execute(
                "SELECT state FROM xp_operation_receipt WHERE tenant_id = ? AND operation_id = ?",
                (tenant, operation))
            rows = await cursor.fetchall()
            # 已核销（applied）的不能被别的状态覆盖；没有任何行要变就什么都不做
            if not any(r["state"] != state and not (r["state"] == "applied" and state != "applied")
                       for r in rows):
                return
            if audit is not None:
                if audit.tenant_id != tenant:
                    raise ValueError("回执审计租户不匹配")
                await tx.execute(
                    "INSERT INTO xp_audit (tenant_id, source, kind, at, actor, session_id, data, "
                    "user_id) VALUES (?, ?, ?, ?, ?, ?, ?, ?)",
                    (tenant, audit.source, audit.kind, audit.at, audit.actor, audit.session_id,
                     json.dumps(audit.data, ensure_ascii=False, allow_nan=False), audit.user_id))
            await tx.execute(
                "UPDATE xp_operation_receipt SET state = ?, updated_at = ? "
                "WHERE tenant_id = ? AND operation_id = ? AND (state <> 'applied' OR ? = 'applied')",
                (state, at, tenant, operation, state))

    async def release(self, tenant: str, operation: str) -> None:
        """只有确认未越过提交边界的认领可以释放。"""
        async with self._db.write() as tx:
            await tx.execute(
                "DELETE FROM xp_operation_receipt WHERE tenant_id = ? AND operation_id = ? "
                "AND (state = 'rejected' OR (state = 'claimed' AND submission_id IS NULL))",
                (tenant, operation))

    async def erase_tenant(self, tenant_id: str) -> None:
        """删掉一个租户的全部回执。"""
        async with self._db.write() as tx:
            await tx.execute("DELETE FROM xp_operation_receipt WHERE tenant_id = ?", (tenant_id,))


__all__ = ["SqliteReceiptStore"]
