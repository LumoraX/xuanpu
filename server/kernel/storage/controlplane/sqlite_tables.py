"""SQLite 控制面 A 层的表：租户与凭据、业务包、密钥、会话（单人自托管）。

由 ``SqliteControlPlane`` 组合使用。语义逐条照内存版与 Postgres 版（排序、冲突与不存在的报错、
``revoke_api_key`` 的返回值、``scan_user_sessions`` 的参数校验）。写都经 ``SqliteDb.write()``（一个
``BEGIN IMMEDIATE`` 写事务），读走只读连接；租户隔离：除认证时按 ``key_id`` 查凭据外，每条语句都带
``tenant_id`` 条件。表名是常量，取值一律走参数绑定。
"""

from __future__ import annotations

import json
import sqlite3
from dataclasses import replace
from typing import TYPE_CHECKING, Any

from server.kernel.errors import ConflictError, NotFoundError, SessionBusyError
from server.kernel.owner.tenancy import ApiKeyRecord, QuotaLimits, Tenant
from server.kernel.storage.controlplane.models import (
    PackageVersionRecord,
    SecretRecord,
    SessionRecord,
)

if TYPE_CHECKING:
    from collections.abc import Sequence

    from server.kernel.storage.sqlite.connection import ActiveTx, SqliteDb

TENANT_TABLE = "xp_tenant"
"""租户行所在的表。"""

A_LAYER_DATA_TABLES = (
    "xp_package_active", "xp_package_version", "xp_api_key", "xp_secret", "xp_session",
    "xp_usage", "xp_audit",
)
"""A 层里除租户表以外带 ``tenant_id`` 的表，按「先删引用别人的」排好（删一个租户时用）。"""

_TENANT_COLUMNS = ("tenant_id, name, status, max_active_sessions, max_daily_tokens, "
                   "max_concurrent_turns, created_at")
_KEY_COLUMNS = ("key_id, tenant_id, name, role, secret_hash, created_at, revoked_at, "
                "can_act_as_user")
_PACKAGE_COLUMNS = ("tenant_id, name, version, digest, manifest_yaml, location, published_at, "
                    "published_by")
_SESSION_COLUMNS = (
    "tenant_id, session_id, package, version, entry, thread_id, status, owner, "
    "lease_expires_at, created_at, updated_at, created_by, metadata, user_id, work_task_id, "
    "contains_external_input"
)
_UNIQUE_CODES = frozenset({sqlite3.SQLITE_CONSTRAINT_PRIMARYKEY, sqlite3.SQLITE_CONSTRAINT_UNIQUE})


def is_unique_violation(exc: sqlite3.IntegrityError) -> bool:
    """是不是主键或唯一约束冲突（外键、非空等别的约束不算）。"""
    return exc.sqlite_errorcode in _UNIQUE_CODES


def _tenant(row: sqlite3.Row) -> Tenant:
    """行 → 租户。"""
    return Tenant(
        tenant_id=row["tenant_id"], name=row["name"], status=row["status"],
        quota=QuotaLimits(max_active_sessions=row["max_active_sessions"],
                          max_daily_tokens=row["max_daily_tokens"],
                          max_concurrent_turns=row["max_concurrent_turns"]),
        created_at=row["created_at"],
    )


def _api_key(row: sqlite3.Row) -> ApiKeyRecord:
    """行 → 凭据。"""
    fields = dict(row)
    fields["can_act_as_user"] = bool(fields["can_act_as_user"])
    return ApiKeyRecord(**fields)


def _session(row: sqlite3.Row) -> SessionRecord:
    """行 → 会话：元数据是 JSON 文本，布尔列是 0/1。"""
    fields = dict(row)
    fields["metadata"] = json.loads(fields["metadata"])
    fields["contains_external_input"] = bool(fields["contains_external_input"])
    return SessionRecord(**fields)


def _session_values(record: SessionRecord) -> tuple[object, ...]:
    """会话 → 按 ``_SESSION_COLUMNS`` 顺序的取值。"""
    return (
        record.tenant_id, record.session_id, record.package, record.version, record.entry,
        record.thread_id, record.status, record.owner, record.lease_expires_at, record.created_at,
        record.updated_at, record.created_by, json.dumps(record.metadata, ensure_ascii=False),
        record.user_id, record.work_task_id, int(record.contains_external_input),
    )


async def erase_tenant_rows(tx: ActiveTx, tenant_id: str, tables: Sequence[str]) -> None:
    """在给定的写事务里按顺序删掉这些表里这个租户的行。"""
    for table in tables:
        await tx.execute(f"DELETE FROM {table} WHERE tenant_id = ?", (tenant_id,))  # noqa: S608


class SqliteTables:
    """租户、凭据、业务包、密钥与会话的 SQLite 读写。"""

    def __init__(self, db: SqliteDb) -> None:
        """记下库连接（读走 ``db.reader``，写经 ``db.write()``）。"""
        self._db = db

    async def _rows(self, sql: str, params: Sequence[object] = ()) -> list[sqlite3.Row]:
        """在只读连接上取多行。"""
        return list(await self._db.reader.execute_fetchall(sql, params))

    async def _row(self, sql: str, params: Sequence[object] = ()) -> sqlite3.Row | None:
        """在只读连接上取一行；没有返回 None。"""
        rows = await self._rows(sql, params)
        return rows[0] if rows else None

    async def _execute(self, sql: str, params: Sequence[object]) -> int:
        """在一个写事务里执行一条语句，返回受影响的行数。"""
        async with self._db.write() as tx:
            cursor = await tx.execute(sql, params)
            return cursor.rowcount

    # --- 租户与凭据 ---

    async def create_tenant(self, tenant: Tenant) -> None:
        """新建租户；标识已存在抛 ``ConflictError``。"""
        quota = tenant.quota
        try:
            await self._execute(
                f"INSERT INTO {TENANT_TABLE} ({_TENANT_COLUMNS}) VALUES (?, ?, ?, ?, ?, ?, ?)",  # noqa: S608
                (tenant.tenant_id, tenant.name, tenant.status, quota.max_active_sessions,
                 quota.max_daily_tokens, quota.max_concurrent_turns, tenant.created_at))
        except sqlite3.IntegrityError as exc:
            if is_unique_violation(exc):
                raise ConflictError(f"租户 {tenant.tenant_id!r} 已存在") from exc
            raise

    async def get_tenant(self, tenant_id: str) -> Tenant | None:
        """按标识取租户。"""
        row = await self._row(f"SELECT {_TENANT_COLUMNS} FROM {TENANT_TABLE} WHERE tenant_id = ?",  # noqa: S608
                              (tenant_id,))
        return _tenant(row) if row is not None else None

    async def list_tenants(self) -> list[Tenant]:
        """列出全部租户，按标识排序。"""
        rows = await self._rows(f"SELECT {_TENANT_COLUMNS} FROM {TENANT_TABLE} ORDER BY tenant_id")  # noqa: S608
        return [_tenant(row) for row in rows]

    async def update_tenant(self, tenant: Tenant) -> None:
        """整体替换租户记录（创建时间不改）；不存在抛 ``NotFoundError``。"""
        quota = tenant.quota
        changed = await self._execute(
            f"UPDATE {TENANT_TABLE} SET name = ?, status = ?, max_active_sessions = ?, "  # noqa: S608
            "max_daily_tokens = ?, max_concurrent_turns = ? WHERE tenant_id = ?",
            (tenant.name, tenant.status, quota.max_active_sessions, quota.max_daily_tokens,
             quota.max_concurrent_turns, tenant.tenant_id))
        if not changed:
            raise NotFoundError(f"租户 {tenant.tenant_id!r} 不存在")

    async def create_api_key(self, record: ApiKeyRecord) -> None:
        """登记一把 API key；标识冲突抛 ``ConflictError``。"""
        try:
            await self._execute(
                f"INSERT INTO xp_api_key ({_KEY_COLUMNS}) VALUES (?, ?, ?, ?, ?, ?, ?, ?)",  # noqa: S608
                (record.key_id, record.tenant_id, record.name, record.role, record.secret_hash,
                 record.created_at, record.revoked_at, int(record.can_act_as_user)))
        except sqlite3.IntegrityError as exc:
            if is_unique_violation(exc):
                raise ConflictError("API key 标识冲突") from exc
            raise

    async def get_api_key(self, key_id: str) -> ApiKeyRecord | None:
        """按标识取 API key（认证发生在知道租户之前，唯一不带租户的查询）。"""
        row = await self._row(f"SELECT {_KEY_COLUMNS} FROM xp_api_key WHERE key_id = ?",  # noqa: S608
                              (key_id,))
        return _api_key(row) if row is not None else None

    async def list_api_keys(self, tenant_id: str) -> list[ApiKeyRecord]:
        """列出租户的 API key，按创建时间排序。"""
        rows = await self._rows(
            f"SELECT {_KEY_COLUMNS} FROM xp_api_key WHERE tenant_id = ? "  # noqa: S608
            "ORDER BY created_at, key_id", (tenant_id,))
        return [_api_key(row) for row in rows]

    async def revoke_api_key(self, tenant_id: str, key_id: str, *, at: float) -> bool:
        """吊销本租户一把仍然有效的 key；返回是否确实吊销了。"""
        changed = await self._execute(
            "UPDATE xp_api_key SET revoked_at = ? "
            "WHERE tenant_id = ? AND key_id = ? AND revoked_at IS NULL", (at, tenant_id, key_id))
        return bool(changed)

    # --- 业务包 ---

    async def add_package_version(self, record: PackageVersionRecord) -> None:
        """登记一个已发布版本；同名同版本已存在抛 ``ConflictError``。"""
        try:
            await self._execute(
                f"INSERT INTO xp_package_version ({_PACKAGE_COLUMNS}) "  # noqa: S608
                "VALUES (?, ?, ?, ?, ?, ?, ?, ?)",
                (record.tenant_id, record.name, record.version, record.digest,
                 record.manifest_yaml, record.location, record.published_at, record.published_by))
        except sqlite3.IntegrityError as exc:
            if is_unique_violation(exc):
                raise ConflictError(
                    f"业务包 {record.name} 的版本 {record.version} 已发布") from exc
            raise

    async def get_package_version(self, tenant_id: str, name: str,
                                  version: str) -> PackageVersionRecord | None:
        """取某个版本。"""
        row = await self._row(
            f"SELECT {_PACKAGE_COLUMNS} FROM xp_package_version "  # noqa: S608
            "WHERE tenant_id = ? AND name = ? AND version = ?", (tenant_id, name, version))
        return PackageVersionRecord(**dict(row)) if row is not None else None

    async def list_package_versions(self, tenant_id: str,
                                    name: str | None = None) -> list[PackageVersionRecord]:
        """列出已发布版本，按发布时间排序。"""
        rows = await self._rows(
            f"SELECT {_PACKAGE_COLUMNS} FROM xp_package_version "  # noqa: S608
            "WHERE tenant_id = ? AND (? IS NULL OR name = ?) ORDER BY published_at, name, version",
            (tenant_id, name, name))
        return [PackageVersionRecord(**dict(row)) for row in rows]

    async def set_active_version(self, tenant_id: str, name: str, version: str, *,
                                 at: float) -> None:
        """把已发布版本设为生效版本；版本不存在抛 ``NotFoundError``（同一写事务里先查后写）。"""
        async with self._db.write() as tx:
            cursor = await tx.execute(
                "SELECT 1 FROM xp_package_version WHERE tenant_id = ? AND name = ? AND version = ?",
                (tenant_id, name, version))
            if await cursor.fetchone() is None:
                raise NotFoundError(f"业务包 {name} 没有版本 {version}")
            await tx.execute(
                "INSERT INTO xp_package_active (tenant_id, name, version, activated_at) "
                "VALUES (?, ?, ?, ?) ON CONFLICT (tenant_id, name) DO UPDATE "
                "SET version = excluded.version, activated_at = excluded.activated_at",
                (tenant_id, name, version, at))

    async def get_active_version(self, tenant_id: str, name: str) -> str | None:
        """取生效版本号；没有设过返回 None。"""
        row = await self._row(
            "SELECT version FROM xp_package_active WHERE tenant_id = ? AND name = ?",
            (tenant_id, name))
        return str(row["version"]) if row is not None else None

    # --- 密钥 ---

    async def put_secret(self, record: SecretRecord) -> None:
        """写入或覆盖一条密钥。"""
        await self._execute(
            "INSERT INTO xp_secret (tenant_id, name, ciphertext, updated_at, updated_by) "
            "VALUES (?, ?, ?, ?, ?) ON CONFLICT (tenant_id, name) DO UPDATE SET "
            "ciphertext = excluded.ciphertext, updated_at = excluded.updated_at, "
            "updated_by = excluded.updated_by",
            (record.tenant_id, record.name, record.ciphertext, record.updated_at,
             record.updated_by))

    async def get_secret(self, tenant_id: str, name: str) -> SecretRecord | None:
        """取一条密钥。"""
        row = await self._row(
            "SELECT tenant_id, name, ciphertext, updated_at, updated_by FROM xp_secret "
            "WHERE tenant_id = ? AND name = ?", (tenant_id, name))
        if row is None:
            return None
        fields = dict(row)
        fields["ciphertext"] = bytes(fields["ciphertext"])
        return SecretRecord(**fields)

    async def list_secret_names(self, tenant_id: str) -> list[str]:
        """列出密钥名，按名字排序。"""
        rows = await self._rows("SELECT name FROM xp_secret WHERE tenant_id = ? ORDER BY name",
                                (tenant_id,))
        return [str(row["name"]) for row in rows]

    async def delete_secret(self, tenant_id: str, name: str) -> bool:
        """删除一条密钥；返回是否确实删掉了。"""
        changed = await self._execute("DELETE FROM xp_secret WHERE tenant_id = ? AND name = ?",
                                      (tenant_id, name))
        return bool(changed)

    # --- 会话 ---

    async def create_session(self, record: SessionRecord) -> None:
        """新建会话；标识冲突抛 ``ConflictError``。"""
        placeholders = ", ".join("?" * 16)
        try:
            await self._execute(
                f"INSERT INTO xp_session ({_SESSION_COLUMNS}) VALUES ({placeholders})",  # noqa: S608
                _session_values(record))
        except sqlite3.IntegrityError as exc:
            if is_unique_violation(exc):
                raise ConflictError("会话标识冲突") from exc
            raise

    async def get_session(self, tenant_id: str, session_id: str) -> SessionRecord | None:
        """取会话。"""
        row = await self._row(
            f"SELECT {_SESSION_COLUMNS} FROM xp_session WHERE tenant_id = ? AND session_id = ?",  # noqa: S608
            (tenant_id, session_id))
        return _session(row) if row is not None else None

    async def list_sessions(self, tenant_id: str, *, status: str | None = None,
                            created_by: str | None = None, limit: int = 50,
                            user_id: str | None = None) -> list[SessionRecord]:
        """列出会话，最近活动的在前；可按状态、创建者与所属员工过滤。"""
        params: dict[str, Any] = {"tenant": tenant_id, "status": status,
                                  "created_by": created_by, "user_id": user_id, "limit": limit}
        rows = await self._db.reader.execute_fetchall(
            f"SELECT {_SESSION_COLUMNS} FROM xp_session WHERE tenant_id = :tenant "  # noqa: S608
            "AND (:status IS NULL OR status = :status) "
            "AND (:created_by IS NULL OR created_by = :created_by) "
            "AND (:user_id IS NULL OR user_id = :user_id) "
            "ORDER BY updated_at DESC, session_id DESC LIMIT :limit", params)
        return [_session(row) for row in rows]

    async def scan_user_sessions(self, tenant_id: str, user_id: str,
                                 after_id: str | None = None,
                                 limit: int = 5) -> list[SessionRecord]:
        """按会话标识升序（码点序）有界扫描本人员工的会话；参数校验与内存版一致。"""
        if type(limit) is not int or not 1 <= limit <= 100:
            raise ValueError("会话扫描分页数量须为1至100")
        if (not isinstance(tenant_id, str) or not tenant_id
                or not isinstance(user_id, str) or not user_id):
            raise ValueError("会话扫描必须指定租户和员工")
        rows = await self._rows(
            f"SELECT {_SESSION_COLUMNS} FROM xp_session WHERE tenant_id = ? AND user_id = ? "  # noqa: S608
            "AND (? IS NULL OR session_id > ?) ORDER BY session_id LIMIT ?",
            (tenant_id, user_id, after_id, after_id, limit))
        return [_session(row) for row in rows]

    async def count_active_sessions(self, tenant_id: str) -> int:
        """租户当前的活动会话数。"""
        row = await self._row(
            "SELECT count(*) AS n FROM xp_session WHERE tenant_id = ? AND status = 'active'",
            (tenant_id,))
        assert row is not None  # count(*) 总有一行
        return int(row["n"])

    async def update_session(self, tenant_id: str, session_id: str, *, at: float,
                             thread_id: str | None = None,
                             status: str | None = None) -> SessionRecord:
        """更新线程标识或状态并刷新活动时间；不存在抛 ``NotFoundError``。"""
        async with self._db.write() as tx:
            cursor = await tx.execute(
                "UPDATE xp_session SET updated_at = ?, thread_id = COALESCE(?, thread_id), "  # noqa: S608
                "status = COALESCE(?, status) WHERE tenant_id = ? AND session_id = ? "
                f"RETURNING {_SESSION_COLUMNS}",
                (at, thread_id, status, tenant_id, session_id))
            rows = list(await cursor.fetchall())
        if not rows:
            raise NotFoundError(f"会话 {session_id!r} 不存在")
        return _session(rows[0])

    async def acquire_lease(self, tenant_id: str, session_id: str, *, owner: str, now: float,
                            ttl_seconds: float) -> SessionRecord:
        """取得或续期持有权：一个写事务里先读后写，判断与写入原子。

        Raises:
            NotFoundError: 会话不存在。
            SessionBusyError: 会话正由另一个实例持有且尚未到期。
        """
        async with self._db.write() as tx:
            cursor = await tx.execute(
                f"SELECT {_SESSION_COLUMNS} FROM xp_session "  # noqa: S608
                "WHERE tenant_id = ? AND session_id = ?", (tenant_id, session_id))
            row = await cursor.fetchone()
            if row is None:
                raise NotFoundError(f"会话 {session_id!r} 不存在")
            record = _session(row)
            if record.held_elsewhere(owner, now):
                assert record.owner is not None  # held_elsewhere 为真时一定有持有者
                raise SessionBusyError(f"会话 {session_id!r} 正由另一个实例持有",
                                       owner=record.owner)
            expires = now + ttl_seconds
            await tx.execute(
                "UPDATE xp_session SET owner = ?, lease_expires_at = ? "
                "WHERE tenant_id = ? AND session_id = ?", (owner, expires, tenant_id, session_id))
        return replace(record, owner=owner, lease_expires_at=expires)

    async def release_lease(self, tenant_id: str, session_id: str, *, owner: str) -> bool:
        """放弃持有权；只有持有者自己能放弃。返回是否确实放弃了。"""
        changed = await self._execute(
            "UPDATE xp_session SET owner = NULL, lease_expires_at = 0 "
            "WHERE tenant_id = ? AND session_id = ? AND owner = ?", (tenant_id, session_id, owner))
        return bool(changed)


__all__ = ["A_LAYER_DATA_TABLES", "TENANT_TABLE", "SqliteTables", "erase_tenant_rows",
           "is_unique_violation"]
