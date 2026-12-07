"""SQLite 版主人目录：自己开一条 ``aiosqlite`` 连接，写操作串在一把锁里，多语句的走显式事务。

表由迁移集合 ``owner`` 建（打开时迁到最新），可以与核心存储共用同一个库文件：WAL 加
``busy_timeout`` 让两边的写互相等一等。时间存定宽 UTC ISO 字符串，读回一律带 UTC 时区。
"""

from __future__ import annotations

import asyncio
import copy
import json
import sqlite3
from contextlib import asynccontextmanager
from datetime import UTC, datetime
from typing import TYPE_CHECKING, Any, cast

import aiosqlite

from server.kernel.errors import ConflictError, NotFoundError
from server.kernel.export import LegacyLink
from server.kernel.owner.directory import LoginTaken
from server.kernel.owner.domain import (
    AuthSession,
    LoginKind,
    LoginMethod,
    OAuthAttempt,
    OneTimeToken,
    Owner,
    OwnerStatus,
    TokenPurpose,
    parse_owner_kind,
)
from server.kernel.scope import OwnerId
from server.kernel.storage.migrations.runner import apply_sqlite

if TYPE_CHECKING:
    from collections.abc import AsyncIterator, Iterable
    from datetime import timedelta
    from pathlib import Path

_BUSY_TIMEOUT_MS = 5000
_TS_FORMAT = "%Y-%m-%dT%H:%M:%S.%f+00:00"

_LOGIN_COLS = ("owner_id, kind, subject, verified_at, created_at, password_hash, email, "
               "failed_count, locked_until")
_SESSION_COLS = "token_hash, owner_id, client, created_at, expires_at, last_seen_at"
_TOKEN_COLS = "token_hash, purpose, expires_at, email, owner_id, payload"
_ATTEMPT_COLS = ("state_hash, provider, code_verifier, nonce, intent, return_to, expires_at, "
                 "link_owner_id, setup_token_hash")
_TABLES_BY_OWNER = ("xp_owner_logins", "xp_owner_sessions", "xp_owner_tokens",
                    "xp_owner_legacy_links", "xp_owner_erasure_progress")


def _ts(value: datetime | None) -> str | None:
    """时间转定宽 UTC 字符串（字符串序等于时间序）；``None`` 保持 ``None``。"""
    return None if value is None else value.astimezone(UTC).strftime(_TS_FORMAT)


def _dt(value: str | None) -> datetime | None:
    """定宽字符串读回带 UTC 时区的时间；``None`` 保持 ``None``。"""
    return None if value is None else datetime.strptime(value, _TS_FORMAT).replace(tzinfo=UTC)


def _need(value: str | None) -> datetime:
    """读非空时间列；库里是空值说明数据坏了，直接报错。"""
    got = _dt(value)
    if got is None:
        raise ValueError("时间列不该为空")
    return got


def _row_to_owner(r: Iterable[Any]) -> Owner:
    """``xp_owners`` 一行转 ``Owner``。"""
    owner_id, status, created_at, erased_at, kind = r
    return Owner(OwnerId(owner_id), status, _dt(created_at), _dt(erased_at),
                 parse_owner_kind(kind))


def _row_to_login(r: tuple[Any, ...]) -> LoginMethod:
    """``xp_owner_logins`` 一行（按 ``_LOGIN_COLS`` 顺序）转 ``LoginMethod``。"""
    return LoginMethod(
        owner_id=OwnerId(r[0]), kind=r[1], subject=r[2], verified_at=_dt(r[3]),
        created_at=_need(r[4]), password_hash=r[5], email=r[6], failed_count=r[7],
        locked_until=_dt(r[8]))


def _row_to_session(r: tuple[Any, ...]) -> AuthSession:
    """``xp_owner_sessions`` 一行转 ``AuthSession``。"""
    return AuthSession(r[0], OwnerId(r[1]), r[2], _need(r[3]), _need(r[4]), _need(r[5]))


def _row_to_token(r: tuple[Any, ...]) -> OneTimeToken:
    """``xp_owner_tokens`` 一行转 ``OneTimeToken``。"""
    return OneTimeToken(
        r[0], r[1], _need(r[2]), email=r[3],
        owner_id=None if r[4] is None else OwnerId(r[4]), payload=json.loads(r[5]))


def _row_to_attempt(r: tuple[Any, ...]) -> OAuthAttempt:
    """``xp_owner_oauth_attempts`` 一行转 ``OAuthAttempt``。"""
    return OAuthAttempt(
        state_hash=r[0], provider=r[1], code_verifier=r[2], nonce=r[3], intent=r[4],
        return_to=r[5], expires_at=_need(r[6]),
        link_owner_id=None if r[7] is None else OwnerId(r[7]), setup_token_hash=r[8])


def _login_params(x: LoginMethod) -> tuple[Any, ...]:
    """登录方式转插入参数（顺序同 ``_LOGIN_COLS``）。"""
    return (x.owner_id, x.kind, x.subject, _ts(x.verified_at), _ts(x.created_at),
            x.password_hash, x.email, x.failed_count, _ts(x.locked_until))


class SqliteOwnerDirectory:
    """``OwnerDirectory`` 的 SQLite 实现；一个实例独占一条连接。"""

    def __init__(self, conn: aiosqlite.Connection) -> None:
        """包住一条已迁移好的连接；用 ``open`` 构造。"""
        self._conn = conn
        self._lock = asyncio.Lock()

    @classmethod
    async def open(cls, path: Path) -> SqliteOwnerDirectory:
        """开库（不存在则建）、设 WAL 与忙等待、迁 ``owner`` 集合。"""
        path.parent.mkdir(parents=True, exist_ok=True)
        conn = await aiosqlite.connect(path, isolation_level=None)
        try:
            await conn.execute("PRAGMA journal_mode=WAL")
            await conn.execute(f"PRAGMA busy_timeout={_BUSY_TIMEOUT_MS}")
            await apply_sqlite(conn, ["owner"])
        except BaseException:
            await conn.close()
            raise
        return cls(conn)

    async def close(self) -> None:
        """关连接。"""
        await self._conn.close()

    @asynccontextmanager
    async def _tx(self) -> AsyncIterator[aiosqlite.Connection]:
        """持锁开 ``BEGIN IMMEDIATE`` 事务；正常退出提交，抛错回滚。"""
        async with self._lock:
            await self._conn.execute("BEGIN IMMEDIATE")
            try:
                yield self._conn
            except BaseException:
                await self._conn.execute("ROLLBACK")
                raise
            await self._conn.execute("COMMIT")

    async def _all(self, sql: str, params: tuple[Any, ...] = ()) -> list[tuple[Any, ...]]:
        """持锁读多行。"""
        async with self._lock:
            cur = await self._conn.execute(sql, params)
            return [tuple(r) for r in await cur.fetchall()]

    async def _one(self, sql: str, params: tuple[Any, ...] = ()) -> tuple[Any, ...] | None:
        """持锁读一行。"""
        rows = await self._all(sql, params)
        return rows[0] if rows else None

    @staticmethod
    async def _require_owner(conn: aiosqlite.Connection, owner_id: OwnerId) -> None:
        """事务内确认主人在；不在抛 ``NotFoundError``。"""
        cur = await conn.execute("SELECT 1 FROM xp_owners WHERE owner_id = ?", (owner_id,))
        if await cur.fetchone() is None:
            raise NotFoundError("主人不存在")

    @staticmethod
    async def _insert_login(conn: aiosqlite.Connection, login: LoginMethod) -> None:
        """事务内插登录方式；(种类, 标识) 撞了抛 ``LoginTaken``。"""
        try:
            await conn.execute(
                f"INSERT INTO xp_owner_logins ({_LOGIN_COLS}) VALUES (?,?,?,?,?,?,?,?,?)",  # noqa: S608
                _login_params(login))
        except sqlite3.IntegrityError as e:
            raise LoginTaken("这个登录方式已被占用") from e

    async def create_owner(self, owner: Owner, login: LoginMethod | None) -> None:
        """同一事务建主人与首个登录方式。"""
        async with self._tx() as conn:
            try:
                await conn.execute(
                    "INSERT INTO xp_owners (owner_id, kind, status, created_at, erased_at) "
                    "VALUES (?,?,?,?,?)",
                    (owner.owner_id, owner.kind, owner.status, _ts(owner.created_at),
                     _ts(owner.erased_at)))
            except sqlite3.IntegrityError as e:
                raise ConflictError("主人已存在") from e
            if login is not None:
                await self._insert_login(conn, login)

    async def get_owner(self, owner_id: OwnerId) -> Owner | None:
        """按 id 取主人。"""
        r = await self._one(
            "SELECT owner_id, status, created_at, erased_at, kind FROM xp_owners WHERE owner_id = ?",
            (owner_id,))
        return None if r is None else _row_to_owner(r)

    async def create_organization(self, owner_id: OwnerId, *, now: datetime) -> Owner:
        """建一位组织主人（无登录方式）；id 已存在抛 ``ConflictError``。"""
        org = Owner(owner_id, "active", now, kind="organization")
        await self.create_owner(org, None)
        return org

    async def set_status(self, owner_id: OwnerId, status: OwnerStatus) -> None:
        """改主人状态；不存在抛 ``NotFoundError``。"""
        async with self._tx() as conn:
            cur = await conn.execute(
                "UPDATE xp_owners SET status = ? WHERE owner_id = ?", (status, owner_id))
            if cur.rowcount == 0:
                raise NotFoundError("主人不存在")

    async def owners_with_status(self, status: OwnerStatus) -> list[OwnerId]:
        """某状态的主人 id，升序。"""
        rows = await self._all(
            "SELECT owner_id FROM xp_owners WHERE status = ? ORDER BY owner_id", (status,))
        return [OwnerId(r[0]) for r in rows]

    async def has_owner(self) -> bool:
        """有活跃或注销中的主人吗。"""
        r = await self._one(
            "SELECT 1 FROM xp_owners WHERE status IN ('active', 'erasing') LIMIT 1")
        return r is not None

    @staticmethod
    async def _drop_rows(conn: aiosqlite.Connection, owner_id: OwnerId, *,
                         keep_legacy: bool = False) -> None:
        """事务内删主人在从表里的行；``keep_legacy`` 时留下旧对应。"""
        for table in _TABLES_BY_OWNER:
            if keep_legacy and table == "xp_owner_legacy_links":
                continue
            await conn.execute(f"DELETE FROM {table} WHERE owner_id = ?", (owner_id,))  # noqa: S608
        await conn.execute(
            "DELETE FROM xp_owner_oauth_attempts WHERE link_owner_id = ?", (owner_id,))

    async def delete_owner(self, owner_id: OwnerId) -> None:
        """注册补偿：删主人及其全部行。"""
        async with self._tx() as conn:
            await self._drop_rows(conn, owner_id)
            await conn.execute("DELETE FROM xp_owners WHERE owner_id = ?", (owner_id,))

    async def tombstone(self, owner_id: OwnerId, erased_at: datetime) -> None:
        """清空从表（旧对应留下），主人行改成墓碑；不存在抛 ``NotFoundError``。"""
        async with self._tx() as conn:
            await self._require_owner(conn, owner_id)
            await self._drop_rows(conn, owner_id, keep_legacy=True)
            await conn.execute(
                "UPDATE xp_owners SET status = 'erased', created_at = NULL, erased_at = ? "
                "WHERE owner_id = ?", (_ts(erased_at), owner_id))

    async def find_login(self, kind: LoginKind, subject: str) -> LoginMethod | None:
        """按种类与标识找登录方式。"""
        r = await self._one(
            f"SELECT {_LOGIN_COLS} FROM xp_owner_logins WHERE kind = ? AND subject = ?",  # noqa: S608
            (kind, subject))
        return None if r is None else _row_to_login(r)

    async def logins(self, owner_id: OwnerId) -> list[LoginMethod]:
        """主人的登录方式，按创建时间、种类排。"""
        rows = await self._all(
            f"SELECT {_LOGIN_COLS} FROM xp_owner_logins WHERE owner_id = ? "  # noqa: S608
            "ORDER BY created_at, kind", (owner_id,))
        return [_row_to_login(r) for r in rows]

    async def add_login(self, login: LoginMethod) -> None:
        """加登录方式；主人不存在抛 ``NotFoundError``，撞了抛 ``LoginTaken``。"""
        async with self._tx() as conn:
            await self._require_owner(conn, login.owner_id)
            await self._insert_login(conn, login)

    async def update_login(self, login: LoginMethod) -> None:
        """只改验证时间与邮箱；不存在或主人对不上抛 ``NotFoundError``。"""
        async with self._tx() as conn:
            cur = await conn.execute(
                "UPDATE xp_owner_logins SET verified_at = ?, email = ? "
                "WHERE kind = ? AND subject = ? AND owner_id = ?",
                (_ts(login.verified_at), login.email, login.kind, login.subject,
                 login.owner_id))
            if cur.rowcount == 0:
                raise NotFoundError("登录方式不存在")

    async def record_login_failure(self, kind: LoginKind, subject: str, *, now: datetime,
                                   threshold: int, lock_for: timedelta) -> None:
        """一条 UPDATE 原子地加一；到阈值锁定并清零。"""
        async with self._tx() as conn:
            cur = await conn.execute(
                "UPDATE xp_owner_logins SET "
                "failed_count = CASE WHEN failed_count + 1 >= ? THEN 0 ELSE failed_count + 1 END, "
                "locked_until = CASE WHEN failed_count + 1 >= ? THEN ? ELSE locked_until END "
                "WHERE kind = ? AND subject = ?",
                (threshold, threshold, _ts(now + lock_for), kind, subject))
            if cur.rowcount == 0:
                raise NotFoundError("登录方式不存在")

    async def reset_login_failures(self, kind: LoginKind, subject: str) -> None:
        """清失败计数与锁定。"""
        async with self._tx() as conn:
            cur = await conn.execute(
                "UPDATE xp_owner_logins SET failed_count = 0, locked_until = NULL "
                "WHERE kind = ? AND subject = ?", (kind, subject))
            if cur.rowcount == 0:
                raise NotFoundError("登录方式不存在")

    async def replace_password_hash(self, kind: LoginKind, subject: str, *, new_hash: str,
                                    expected_old: str | None) -> bool:
        """换摘要；给了 ``expected_old`` 时只在库里仍是它时换。"""
        async with self._tx() as conn:
            cur = await conn.execute(
                "UPDATE xp_owner_logins SET password_hash = ? "
                "WHERE kind = ? AND subject = ? AND (? IS NULL OR password_hash = ?)",
                (new_hash, kind, subject, expected_old, expected_old))
            return cur.rowcount > 0

    async def remove_login(self, owner_id: OwnerId, kind: LoginKind, subject: str) -> bool:
        """删登录方式，返回是否真删了。"""
        async with self._tx() as conn:
            cur = await conn.execute(
                "DELETE FROM xp_owner_logins WHERE kind = ? AND subject = ? AND owner_id = ?",
                (kind, subject, owner_id))
            return cur.rowcount > 0

    async def create_session(self, s: AuthSession) -> None:
        """建会话；主人不存在抛 ``NotFoundError``。"""
        async with self._tx() as conn:
            await self._require_owner(conn, s.owner_id)
            await conn.execute(
                f"INSERT OR REPLACE INTO xp_owner_sessions ({_SESSION_COLS}) "  # noqa: S608
                "VALUES (?,?,?,?,?,?)",
                (s.token_hash, s.owner_id, s.client, _ts(s.created_at), _ts(s.expires_at),
                 _ts(s.last_seen_at)))

    async def session(self, token_hash: str, now: datetime) -> tuple[AuthSession, Owner] | None:
        """联查会话与主人；过期的不返回。"""
        r = await self._one(
            "SELECT s.token_hash, s.owner_id, s.client, s.created_at, s.expires_at, "
            "s.last_seen_at, o.owner_id, o.status, o.created_at, o.erased_at, o.kind "
            "FROM xp_owner_sessions s JOIN xp_owners o ON o.owner_id = s.owner_id "
            "WHERE s.token_hash = ? AND s.expires_at > ?", (token_hash, _ts(now)))
        if r is None:
            return None
        return _row_to_session(r[:6]), _row_to_owner(r[6:])

    async def touch_session(self, token_hash: str, at: datetime) -> bool:
        """更新最近使用时间；会话不在返回 ``False``。"""
        async with self._tx() as conn:
            cur = await conn.execute(
                "UPDATE xp_owner_sessions SET last_seen_at = ? WHERE token_hash = ?",
                (_ts(at), token_hash))
            return cur.rowcount > 0

    async def delete_session(self, token_hash: str) -> bool:
        """删一条会话，返回是否真删了。"""
        async with self._tx() as conn:
            cur = await conn.execute(
                "DELETE FROM xp_owner_sessions WHERE token_hash = ?", (token_hash,))
            return cur.rowcount > 0

    async def delete_sessions(self, owner_id: OwnerId, *, keep: str | None = None) -> int:
        """删主人的会话（可留一条），返回删了几条。"""
        async with self._tx() as conn:
            cur = await conn.execute(
                "DELETE FROM xp_owner_sessions WHERE owner_id = ? AND (? IS NULL OR token_hash <> ?)",
                (owner_id, keep, keep))
            return cur.rowcount

    async def sessions(self, owner_id: OwnerId, now: datetime) -> list[AuthSession]:
        """未过期的会话，按创建时间倒序。"""
        rows = await self._all(
            f"SELECT {_SESSION_COLS} FROM xp_owner_sessions "  # noqa: S608
            "WHERE owner_id = ? AND expires_at > ? ORDER BY created_at DESC, token_hash DESC",
            (owner_id, _ts(now)))
        return [_row_to_session(r) for r in rows]

    async def put_token(self, t: OneTimeToken) -> None:
        """存一次性令牌；带 ``owner_id`` 而主人不存在抛 ``NotFoundError``。"""
        payload = json.dumps(copy.deepcopy(dict(t.payload)), ensure_ascii=False)
        async with self._tx() as conn:
            if t.owner_id is not None:
                await self._require_owner(conn, t.owner_id)
            await conn.execute(
                f"INSERT OR REPLACE INTO xp_owner_tokens ({_TOKEN_COLS}) "  # noqa: S608
                "VALUES (?,?,?,?,?,?)",
                (t.token_hash, t.purpose, _ts(t.expires_at), t.email, t.owner_id, payload))

    async def take_token(
        self, token_hash: str, purpose: TokenPurpose, now: datetime,
    ) -> OneTimeToken | None:
        """原子地删并返回；过期的删掉返回 ``None``；目的不对返回 ``None`` 且保留。"""
        async with self._tx() as conn:
            cur = await conn.execute(
                f"SELECT {_TOKEN_COLS} FROM xp_owner_tokens "  # noqa: S608
                "WHERE token_hash = ? AND purpose = ?", (token_hash, purpose))
            r = await cur.fetchone()
            if r is None:
                return None
            await conn.execute("DELETE FROM xp_owner_tokens WHERE token_hash = ?", (token_hash,))
            token = _row_to_token(tuple(r))
        return None if token.expires_at <= now else token

    async def delete_tokens(
        self, *, owner_id: OwnerId | None = None, email: str | None = None,
        purpose: TokenPurpose,
    ) -> int:
        """按主人与邮箱（都给取 AND）删某目的的令牌；都不给抛 ``ValueError``。"""
        if owner_id is None and email is None:
            raise ValueError("delete_tokens 要给 owner_id 或 email")
        async with self._tx() as conn:
            cur = await conn.execute(
                "DELETE FROM xp_owner_tokens WHERE purpose = ? "
                "AND (? IS NULL OR owner_id = ?) AND (? IS NULL OR email = ?)",
                (purpose, owner_id, owner_id, email, email))
            return cur.rowcount

    async def put_attempt(self, a: OAuthAttempt) -> None:
        """存 OAuth 尝试。"""
        async with self._tx() as conn:
            await conn.execute(
                f"INSERT OR REPLACE INTO xp_owner_oauth_attempts ({_ATTEMPT_COLS}) "  # noqa: S608
                "VALUES (?,?,?,?,?,?,?,?,?)",
                (a.state_hash, a.provider, a.code_verifier, a.nonce, a.intent, a.return_to,
                 _ts(a.expires_at), a.link_owner_id, a.setup_token_hash))

    async def take_attempt(self, state_hash: str, now: datetime) -> OAuthAttempt | None:
        """原子地删并返回；过期返回 ``None``。"""
        async with self._tx() as conn:
            cur = await conn.execute(
                f"SELECT {_ATTEMPT_COLS} FROM xp_owner_oauth_attempts "  # noqa: S608
                "WHERE state_hash = ?", (state_hash,))
            r = await cur.fetchone()
            if r is None:
                return None
            await conn.execute(
                "DELETE FROM xp_owner_oauth_attempts WHERE state_hash = ?", (state_hash,))
            attempt = _row_to_attempt(tuple(r))
        return None if attempt.expires_at <= now else attempt

    async def link_legacy(self, link: LegacyLink, at: datetime) -> bool:
        """记旧对应；新建返回 ``True``，已有返回 ``False`` 且不改。"""
        async with self._tx() as conn:
            await self._require_owner(conn, link.owner_id)
            cur = await conn.execute(
                "INSERT OR IGNORE INTO xp_owner_legacy_links (tenant_id, user_id, owner_id, "
                "linked_at) VALUES (?,?,?,?)",
                (link.tenant_id, link.user_id, link.owner_id, _ts(at)))
            return cur.rowcount > 0

    async def legacy_link(self, tenant_id: str, user_id: str) -> LegacyLink | None:
        """按旧租户与员工找对应。"""
        r = await self._one(
            "SELECT owner_id, tenant_id, user_id FROM xp_owner_legacy_links "
            "WHERE tenant_id = ? AND user_id = ?", (tenant_id, user_id))
        return None if r is None else LegacyLink(OwnerId(r[0]), r[1], r[2])

    async def legacy_links(self, owner_id: OwnerId) -> list[LegacyLink]:
        """主人名下的旧对应，按旧租户、员工排。"""
        rows = await self._all(
            "SELECT owner_id, tenant_id, user_id FROM xp_owner_legacy_links "
            "WHERE owner_id = ? ORDER BY tenant_id, user_id", (owner_id,))
        return [LegacyLink(OwnerId(r[0]), r[1], r[2]) for r in rows]

    async def legacy_count(self) -> int:
        """旧对应总数。"""
        r = await self._one("SELECT COUNT(*) FROM xp_owner_legacy_links")
        return cast("int", r[0]) if r else 0

    async def erasure_done(self, owner_id: OwnerId) -> frozenset[str]:
        """注销已完成的步骤名。"""
        rows = await self._all(
            "SELECT step FROM xp_owner_erasure_progress WHERE owner_id = ?", (owner_id,))
        return frozenset(r[0] for r in rows)

    async def mark_erasure_step(self, owner_id: OwnerId, step: str, at: datetime) -> None:
        """标记完成一步；重复标记不报错。"""
        async with self._tx() as conn:
            await conn.execute(
                "INSERT OR IGNORE INTO xp_owner_erasure_progress (owner_id, step, done_at) "
                "VALUES (?,?,?)", (owner_id, step, _ts(at)))

    async def purge_expired(self, now: datetime) -> int:
        """删过期的会话、令牌、OAuth 尝试，返回总数。"""
        n = 0
        async with self._tx() as conn:
            for table in ("xp_owner_sessions", "xp_owner_tokens", "xp_owner_oauth_attempts"):
                cur = await conn.execute(
                    f"DELETE FROM {table} WHERE expires_at <= ?", (_ts(now),))  # noqa: S608
                n += cur.rowcount
        return n


__all__ = ["SqliteOwnerDirectory"]
