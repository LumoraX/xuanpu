"""Postgres 版主人目录：经连接池存取，多语句的操作一个事务；表由 ``xuanpu migrate`` 建。

不开行级安全（这些表要在还没有 ``Scope`` 时按邮箱、令牌摘要查），也不建外键，所以「引用了不存在的
主人」由事务里的显式查询（``FOR SHARE`` 锁住主人行，防并发删除）判定。时间列是 ``TIMESTAMPTZ``，
读回一律转成 UTC。
"""

from __future__ import annotations

import copy
import json
from datetime import UTC
from typing import TYPE_CHECKING, Any

import asyncpg

from server.kernel.errors import ConflictError, NotFoundError
from server.kernel.export import LegacyLink
from server.kernel.owner.directory import LoginTaken
from server.kernel.owner.domain import (
    AuthSession,
    LoginMethod,
    OAuthAttempt,
    OneTimeToken,
    Owner,
    parse_owner_kind,
)
from server.kernel.scope import OwnerId

if TYPE_CHECKING:
    from datetime import datetime, timedelta

    from asyncpg.pool import PoolConnectionProxy
    from taifeng_stores import SqlNamespace

    from server.kernel.owner.domain import LoginKind, OwnerStatus, TokenPurpose

if TYPE_CHECKING:
    Connection = asyncpg.Connection | PoolConnectionProxy

_LOGIN_COLS = ("owner_id, kind, subject, verified_at, created_at, password_hash, email, "
               "failed_count, locked_until")
_SESSION_COLS = "token_hash, owner_id, client, created_at, expires_at, last_seen_at"
_TOKEN_COLS = "token_hash, purpose, expires_at, email, owner_id, payload"
_ATTEMPT_COLS = ("state_hash, provider, code_verifier, nonce, intent, return_to, expires_at, "
                 "link_owner_id, setup_token_hash")
_BY_OWNER = ("owner_logins", "owner_sessions", "owner_tokens", "owner_legacy_links",
             "owner_erasure_progress")


def _utc(value: datetime | None) -> datetime | None:
    """时间统一成 UTC（asyncpg 读回的已是带时区的，这里保证口径一致）；``None`` 不变。"""
    return None if value is None else value.astimezone(UTC)


def _need(value: datetime | None) -> datetime:
    """读非空时间列；空值说明数据坏了，直接报错。"""
    got = _utc(value)
    if got is None:
        raise ValueError("时间列不该为空")
    return got


def _row_to_owner(r: asyncpg.Record) -> Owner:
    """``owners`` 一行转 ``Owner``。"""
    return Owner(OwnerId(r["owner_id"]), r["status"], _utc(r["created_at"]), _utc(r["erased_at"]),
                 parse_owner_kind(r["kind"]))


def _row_to_login(r: asyncpg.Record) -> LoginMethod:
    """``owner_logins`` 一行转 ``LoginMethod``。"""
    return LoginMethod(
        owner_id=OwnerId(r["owner_id"]), kind=r["kind"], subject=r["subject"],
        verified_at=_utc(r["verified_at"]), created_at=_need(r["created_at"]),
        password_hash=r["password_hash"], email=r["email"], failed_count=r["failed_count"],
        locked_until=_utc(r["locked_until"]))


def _row_to_session(r: asyncpg.Record) -> AuthSession:
    """``owner_sessions`` 一行转 ``AuthSession``。"""
    return AuthSession(r["token_hash"], OwnerId(r["owner_id"]), r["client"],
                       _need(r["created_at"]), _need(r["expires_at"]), _need(r["last_seen_at"]))


def _row_to_token(r: asyncpg.Record) -> OneTimeToken:
    """``owner_tokens`` 一行转 ``OneTimeToken``。"""
    oid = r["owner_id"]
    return OneTimeToken(r["token_hash"], r["purpose"], _need(r["expires_at"]), email=r["email"],
                        owner_id=None if oid is None else OwnerId(oid),
                        payload=json.loads(r["payload"]))


def _row_to_attempt(r: asyncpg.Record) -> OAuthAttempt:
    """``owner_oauth_attempts`` 一行转 ``OAuthAttempt``。"""
    oid = r["link_owner_id"]
    return OAuthAttempt(
        state_hash=r["state_hash"], provider=r["provider"], code_verifier=r["code_verifier"],
        nonce=r["nonce"], intent=r["intent"], return_to=r["return_to"],
        expires_at=_need(r["expires_at"]), link_owner_id=None if oid is None else OwnerId(oid),
        setup_token_hash=r["setup_token_hash"])


def _count(status: str) -> int:
    """从 asyncpg 的命令状态串（如 ``DELETE 3``）取受影响行数。"""
    return int(status.rsplit(" ", 1)[-1])


class PostgresOwnerDirectory:
    """``OwnerDirectory`` 的 Postgres 实现；连接池由调用方开关。"""

    def __init__(self, pool: asyncpg.Pool, namespace: SqlNamespace) -> None:
        """记下连接池与命名空间（表名前缀 ``xp_``）。"""
        self._pool = pool
        self._t = {n: namespace.table(n) for n in (
            "owners", "owner_logins", "owner_sessions", "owner_tokens",
            "owner_oauth_attempts", "owner_legacy_links", "owner_erasure_progress")}

    async def _require_owner(self, conn: Connection, owner_id: OwnerId) -> None:
        """事务内确认主人在（共享锁住这一行）；不在抛 ``NotFoundError``。"""
        found = await conn.fetchval(
            f"SELECT 1 FROM {self._t['owners']} WHERE owner_id = $1 FOR SHARE", owner_id)  # noqa: S608
        if found is None:
            raise NotFoundError("主人不存在")

    async def _insert_login(self, conn: Connection, x: LoginMethod) -> None:
        """事务内插登录方式；(种类, 标识) 撞了抛 ``LoginTaken``。"""
        try:
            await conn.execute(
                f"INSERT INTO {self._t['owner_logins']} ({_LOGIN_COLS}) "  # noqa: S608
                "VALUES ($1,$2,$3,$4,$5,$6,$7,$8,$9)",
                x.owner_id, x.kind, x.subject, x.verified_at, x.created_at, x.password_hash,
                x.email, x.failed_count, x.locked_until)
        except asyncpg.UniqueViolationError as e:
            raise LoginTaken("这个登录方式已被占用") from e

    async def create_owner(self, owner: Owner, login: LoginMethod | None) -> None:
        """同一事务建主人与首个登录方式。"""
        async with self._pool.acquire() as conn, conn.transaction():
            status = await conn.execute(
                f"INSERT INTO {self._t['owners']} (owner_id, kind, status, created_at, erased_at) "  # noqa: S608
                "VALUES ($1,$2,$3,$4,$5) ON CONFLICT (owner_id) DO NOTHING",
                owner.owner_id, owner.kind, owner.status, owner.created_at, owner.erased_at)
            if _count(status) == 0:
                raise ConflictError("主人已存在")
            if login is not None:
                await self._insert_login(conn, login)

    async def get_owner(self, owner_id: OwnerId) -> Owner | None:
        """按 id 取主人。"""
        r = await self._pool.fetchrow(
            f"SELECT owner_id, status, created_at, erased_at, kind FROM {self._t['owners']} "  # noqa: S608
            "WHERE owner_id = $1", owner_id)
        return None if r is None else _row_to_owner(r)

    async def create_organization(self, owner_id: OwnerId, *, now: datetime) -> Owner:
        """建一位组织主人（无登录方式）；id 已存在抛 ``ConflictError``。"""
        org = Owner(owner_id, "active", now, kind="organization")
        await self.create_owner(org, None)
        return org

    async def set_status(self, owner_id: OwnerId, status: OwnerStatus) -> None:
        """改主人状态；不存在抛 ``NotFoundError``。"""
        done = await self._pool.execute(
            f"UPDATE {self._t['owners']} SET status = $2 WHERE owner_id = $1",  # noqa: S608
            owner_id, status)
        if _count(done) == 0:
            raise NotFoundError("主人不存在")

    async def owners_with_status(self, status: OwnerStatus) -> list[OwnerId]:
        """某状态的主人 id，升序。"""
        rows = await self._pool.fetch(
            f"SELECT owner_id FROM {self._t['owners']} WHERE status = $1 "  # noqa: S608
            "ORDER BY owner_id", status)
        return [OwnerId(r["owner_id"]) for r in rows]

    async def has_owner(self) -> bool:
        """有活跃或注销中的主人吗。"""
        found = await self._pool.fetchval(
            f"SELECT 1 FROM {self._t['owners']} WHERE status IN ('active', 'erasing') LIMIT 1")  # noqa: S608
        return found is not None

    async def _drop_rows(self, conn: Connection, owner_id: OwnerId, *,
                         keep_legacy: bool = False) -> None:
        """事务内删主人在从表里的行；``keep_legacy`` 时留下旧对应。"""
        for name in _BY_OWNER:
            if keep_legacy and name == "owner_legacy_links":
                continue
            await conn.execute(f"DELETE FROM {self._t[name]} WHERE owner_id = $1", owner_id)  # noqa: S608
        await conn.execute(
            f"DELETE FROM {self._t['owner_oauth_attempts']} WHERE link_owner_id = $1",  # noqa: S608
            owner_id)

    async def delete_owner(self, owner_id: OwnerId) -> None:
        """注册补偿：删主人及其全部行。"""
        async with self._pool.acquire() as conn, conn.transaction():
            await self._drop_rows(conn, owner_id)
            await conn.execute(f"DELETE FROM {self._t['owners']} WHERE owner_id = $1",  # noqa: S608
                               owner_id)

    async def tombstone(self, owner_id: OwnerId, erased_at: datetime) -> None:
        """清空从表（旧对应留下），主人行改成墓碑；不存在抛 ``NotFoundError``。"""
        async with self._pool.acquire() as conn, conn.transaction():
            await self._require_owner(conn, owner_id)
            await self._drop_rows(conn, owner_id, keep_legacy=True)
            await conn.execute(
                f"UPDATE {self._t['owners']} SET status = 'erased', created_at = NULL, "  # noqa: S608
                "erased_at = $2 WHERE owner_id = $1", owner_id, erased_at)

    async def find_login(self, kind: LoginKind, subject: str) -> LoginMethod | None:
        """按种类与标识找登录方式。"""
        r = await self._pool.fetchrow(
            f"SELECT {_LOGIN_COLS} FROM {self._t['owner_logins']} "  # noqa: S608
            "WHERE kind = $1 AND subject = $2", kind, subject)
        return None if r is None else _row_to_login(r)

    async def logins(self, owner_id: OwnerId) -> list[LoginMethod]:
        """主人的登录方式，按创建时间、种类排。"""
        rows = await self._pool.fetch(
            f"SELECT {_LOGIN_COLS} FROM {self._t['owner_logins']} WHERE owner_id = $1 "  # noqa: S608
            "ORDER BY created_at, kind", owner_id)
        return [_row_to_login(r) for r in rows]

    async def add_login(self, login: LoginMethod) -> None:
        """加登录方式；主人不存在抛 ``NotFoundError``，撞了抛 ``LoginTaken``。"""
        async with self._pool.acquire() as conn, conn.transaction():
            await self._require_owner(conn, login.owner_id)
            await self._insert_login(conn, login)

    async def update_login(self, login: LoginMethod) -> None:
        """只改验证时间与邮箱；不存在或主人对不上抛 ``NotFoundError``。"""
        done = await self._pool.execute(
            f"UPDATE {self._t['owner_logins']} SET verified_at = $4, email = $5 "  # noqa: S608
            "WHERE kind = $1 AND subject = $2 AND owner_id = $3",
            login.kind, login.subject, login.owner_id, login.verified_at, login.email)
        if _count(done) == 0:
            raise NotFoundError("登录方式不存在")

    async def record_login_failure(self, kind: LoginKind, subject: str, *, now: datetime,
                                   threshold: int, lock_for: timedelta) -> None:
        """一条 UPDATE 原子地加一；到阈值锁定并清零（行锁让并发的失败排队，不丢计数）。"""
        done = await self._pool.execute(
            f"UPDATE {self._t['owner_logins']} SET "  # noqa: S608
            "failed_count = CASE WHEN failed_count + 1 >= $3 THEN 0 ELSE failed_count + 1 END, "
            "locked_until = CASE WHEN failed_count + 1 >= $3 THEN $4 ELSE locked_until END "
            "WHERE kind = $1 AND subject = $2", kind, subject, threshold, now + lock_for)
        if _count(done) == 0:
            raise NotFoundError("登录方式不存在")

    async def reset_login_failures(self, kind: LoginKind, subject: str) -> None:
        """清失败计数与锁定。"""
        done = await self._pool.execute(
            f"UPDATE {self._t['owner_logins']} SET failed_count = 0, locked_until = NULL "  # noqa: S608
            "WHERE kind = $1 AND subject = $2", kind, subject)
        if _count(done) == 0:
            raise NotFoundError("登录方式不存在")

    async def replace_password_hash(self, kind: LoginKind, subject: str, *, new_hash: str,
                                    expected_old: str | None) -> bool:
        """换摘要；给了 ``expected_old`` 时只在库里仍是它时换。"""
        done = await self._pool.execute(
            f"UPDATE {self._t['owner_logins']} SET password_hash = $3 "  # noqa: S608
            "WHERE kind = $1 AND subject = $2 AND ($4::text IS NULL OR password_hash = $4)",
            kind, subject, new_hash, expected_old)
        return _count(done) > 0

    async def remove_login(self, owner_id: OwnerId, kind: LoginKind, subject: str) -> bool:
        """删登录方式，返回是否真删了。"""
        done = await self._pool.execute(
            f"DELETE FROM {self._t['owner_logins']} "  # noqa: S608
            "WHERE kind = $1 AND subject = $2 AND owner_id = $3", kind, subject, owner_id)
        return _count(done) > 0

    async def create_session(self, s: AuthSession) -> None:
        """建会话；主人不存在抛 ``NotFoundError``。"""
        async with self._pool.acquire() as conn, conn.transaction():
            await self._require_owner(conn, s.owner_id)
            await conn.execute(
                f"INSERT INTO {self._t['owner_sessions']} ({_SESSION_COLS}) "  # noqa: S608
                "VALUES ($1,$2,$3,$4,$5,$6) ON CONFLICT (token_hash) DO UPDATE SET "
                "owner_id = EXCLUDED.owner_id, client = EXCLUDED.client, "
                "created_at = EXCLUDED.created_at, expires_at = EXCLUDED.expires_at, "
                "last_seen_at = EXCLUDED.last_seen_at",
                s.token_hash, s.owner_id, s.client, s.created_at, s.expires_at, s.last_seen_at)

    async def session(self, token_hash: str, now: datetime) -> tuple[AuthSession, Owner] | None:
        """联查会话与主人；过期的不返回。"""
        r = await self._pool.fetchrow(
            "SELECT s.token_hash, s.owner_id, s.client, s.created_at, s.expires_at, "  # noqa: S608
            "s.last_seen_at, o.status, o.created_at AS o_created_at, o.erased_at, o.kind "
            f"FROM {self._t['owner_sessions']} s JOIN {self._t['owners']} o "
            "ON o.owner_id = s.owner_id WHERE s.token_hash = $1 AND s.expires_at > $2",
            token_hash, now)
        if r is None:
            return None
        owner = Owner(OwnerId(r["owner_id"]), r["status"], _utc(r["o_created_at"]),
                      _utc(r["erased_at"]), parse_owner_kind(r["kind"]))
        return _row_to_session(r), owner

    async def touch_session(self, token_hash: str, at: datetime) -> bool:
        """更新最近使用时间；会话不在返回 ``False``。"""
        done = await self._pool.execute(
            f"UPDATE {self._t['owner_sessions']} SET last_seen_at = $2 "  # noqa: S608
            "WHERE token_hash = $1", token_hash, at)
        return _count(done) > 0

    async def delete_session(self, token_hash: str) -> bool:
        """删一条会话，返回是否真删了。"""
        done = await self._pool.execute(
            f"DELETE FROM {self._t['owner_sessions']} WHERE token_hash = $1", token_hash)  # noqa: S608
        return _count(done) > 0

    async def delete_sessions(self, owner_id: OwnerId, *, keep: str | None = None) -> int:
        """删主人的会话（可留一条），返回删了几条。"""
        done = await self._pool.execute(
            f"DELETE FROM {self._t['owner_sessions']} WHERE owner_id = $1 "  # noqa: S608
            "AND ($2::text IS NULL OR token_hash <> $2)", owner_id, keep)
        return _count(done)

    async def sessions(self, owner_id: OwnerId, now: datetime) -> list[AuthSession]:
        """未过期的会话，按创建时间倒序。"""
        rows = await self._pool.fetch(
            f"SELECT {_SESSION_COLS} FROM {self._t['owner_sessions']} "  # noqa: S608
            "WHERE owner_id = $1 AND expires_at > $2 ORDER BY created_at DESC, token_hash DESC",
            owner_id, now)
        return [_row_to_session(r) for r in rows]

    async def put_token(self, t: OneTimeToken) -> None:
        """存一次性令牌；带 ``owner_id`` 而主人不存在抛 ``NotFoundError``。"""
        payload = json.dumps(copy.deepcopy(dict(t.payload)), ensure_ascii=False)
        async with self._pool.acquire() as conn, conn.transaction():
            if t.owner_id is not None:
                await self._require_owner(conn, t.owner_id)
            await conn.execute(
                f"INSERT INTO {self._t['owner_tokens']} ({_TOKEN_COLS}) "  # noqa: S608
                "VALUES ($1,$2,$3,$4,$5,$6::jsonb) ON CONFLICT (token_hash) DO UPDATE SET "
                "purpose = EXCLUDED.purpose, expires_at = EXCLUDED.expires_at, "
                "email = EXCLUDED.email, owner_id = EXCLUDED.owner_id, "
                "payload = EXCLUDED.payload",
                t.token_hash, t.purpose, t.expires_at, t.email, t.owner_id, payload)

    async def take_token(
        self, token_hash: str, purpose: TokenPurpose, now: datetime,
    ) -> OneTimeToken | None:
        """原子地删并返回（``DELETE … RETURNING``）；过期的删掉返回 ``None``；目的不对保留。"""
        r = await self._pool.fetchrow(
            f"DELETE FROM {self._t['owner_tokens']} WHERE token_hash = $1 AND purpose = $2 "  # noqa: S608
            f"RETURNING {_TOKEN_COLS}", token_hash, purpose)
        if r is None:
            return None
        token = _row_to_token(r)
        return None if token.expires_at <= now else token

    async def delete_tokens(
        self, *, owner_id: OwnerId | None = None, email: str | None = None,
        purpose: TokenPurpose,
    ) -> int:
        """按主人与邮箱（都给取 AND）删某目的的令牌；都不给抛 ``ValueError``。"""
        if owner_id is None and email is None:
            raise ValueError("delete_tokens 要给 owner_id 或 email")
        done = await self._pool.execute(
            f"DELETE FROM {self._t['owner_tokens']} WHERE purpose = $1 "  # noqa: S608
            "AND ($2::text IS NULL OR owner_id = $2) AND ($3::text IS NULL OR email = $3)",
            purpose, owner_id, email)
        return _count(done)

    async def put_attempt(self, a: OAuthAttempt) -> None:
        """存 OAuth 尝试。"""
        await self._pool.execute(
            f"INSERT INTO {self._t['owner_oauth_attempts']} ({_ATTEMPT_COLS}) "  # noqa: S608
            "VALUES ($1,$2,$3,$4,$5,$6,$7,$8,$9) ON CONFLICT (state_hash) DO UPDATE SET "
            "provider = EXCLUDED.provider, code_verifier = EXCLUDED.code_verifier, "
            "nonce = EXCLUDED.nonce, intent = EXCLUDED.intent, return_to = EXCLUDED.return_to, "
            "expires_at = EXCLUDED.expires_at, link_owner_id = EXCLUDED.link_owner_id, "
            "setup_token_hash = EXCLUDED.setup_token_hash",
            a.state_hash, a.provider, a.code_verifier, a.nonce, a.intent, a.return_to,
            a.expires_at, a.link_owner_id, a.setup_token_hash)

    async def take_attempt(self, state_hash: str, now: datetime) -> OAuthAttempt | None:
        """原子地删并返回（``DELETE … RETURNING``）；过期返回 ``None``。"""
        r = await self._pool.fetchrow(
            f"DELETE FROM {self._t['owner_oauth_attempts']} WHERE state_hash = $1 "  # noqa: S608
            f"RETURNING {_ATTEMPT_COLS}", state_hash)
        if r is None:
            return None
        attempt = _row_to_attempt(r)
        return None if attempt.expires_at <= now else attempt

    async def link_legacy(self, link: LegacyLink, at: datetime) -> bool:
        """记旧对应；新建返回 ``True``，已有返回 ``False`` 且不改。"""
        async with self._pool.acquire() as conn, conn.transaction():
            await self._require_owner(conn, link.owner_id)
            done = await conn.execute(
                f"INSERT INTO {self._t['owner_legacy_links']} "  # noqa: S608
                "(tenant_id, user_id, owner_id, linked_at) VALUES ($1,$2,$3,$4) "
                "ON CONFLICT (tenant_id, user_id) DO NOTHING",
                link.tenant_id, link.user_id, link.owner_id, at)
            return _count(done) > 0

    async def legacy_link(self, tenant_id: str, user_id: str) -> LegacyLink | None:
        """按旧租户与员工找对应。"""
        r = await self._pool.fetchrow(
            "SELECT owner_id, tenant_id, user_id "  # noqa: S608
            f"FROM {self._t['owner_legacy_links']} WHERE tenant_id = $1 AND user_id = $2",
            tenant_id, user_id)
        return None if r is None else LegacyLink(OwnerId(r["owner_id"]), r["tenant_id"],
                                                 r["user_id"])

    async def legacy_links(self, owner_id: OwnerId) -> list[LegacyLink]:
        """主人名下的旧对应，按旧租户、员工排。"""
        rows = await self._pool.fetch(
            "SELECT owner_id, tenant_id, user_id "  # noqa: S608
            f"FROM {self._t['owner_legacy_links']} WHERE owner_id = $1 "
            "ORDER BY tenant_id COLLATE \"C\", user_id COLLATE \"C\"", owner_id)
        return [LegacyLink(OwnerId(r["owner_id"]), r["tenant_id"], r["user_id"]) for r in rows]

    async def legacy_count(self) -> int:
        """旧对应总数。"""
        n: Any = await self._pool.fetchval(
            f"SELECT COUNT(*) FROM {self._t['owner_legacy_links']}")  # noqa: S608
        return int(n)

    async def erasure_done(self, owner_id: OwnerId) -> frozenset[str]:
        """注销已完成的步骤名。"""
        rows = await self._pool.fetch(
            f"SELECT step FROM {self._t['owner_erasure_progress']} WHERE owner_id = $1",  # noqa: S608
            owner_id)
        return frozenset(r["step"] for r in rows)

    async def mark_erasure_step(self, owner_id: OwnerId, step: str, at: datetime) -> None:
        """标记完成一步；重复标记不报错。"""
        await self._pool.execute(
            f"INSERT INTO {self._t['owner_erasure_progress']} (owner_id, step, done_at) "  # noqa: S608
            "VALUES ($1,$2,$3) ON CONFLICT (owner_id, step) DO NOTHING", owner_id, step, at)

    async def purge_expired(self, now: datetime) -> int:
        """删过期的会话、令牌、OAuth 尝试，返回总数。"""
        n = 0
        async with self._pool.acquire() as conn, conn.transaction():
            for name in ("owner_sessions", "owner_tokens", "owner_oauth_attempts"):
                done = await conn.execute(
                    f"DELETE FROM {self._t[name]} WHERE expires_at <= $1", now)  # noqa: S608
                n += _count(done)
        return n


__all__ = ["PostgresOwnerDirectory"]
