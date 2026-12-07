"""内存版主人目录：字典加一把锁；返回值都是冻结 dataclass，调用方改不到库里。"""

from __future__ import annotations

import asyncio
import copy
from dataclasses import replace
from typing import TYPE_CHECKING

from server.kernel.errors import ConflictError, NotFoundError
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
)

if TYPE_CHECKING:
    from datetime import datetime, timedelta

    from server.kernel.export import LegacyLink
    from server.kernel.scope import OwnerId


class MemoryOwnerDirectory:
    """``OwnerDirectory`` 的内存实现，重启即丢，给开发与测试用。"""

    def __init__(self) -> None:
        """建空表与锁。"""
        self._lock = asyncio.Lock()
        self._owners: dict[OwnerId, Owner] = {}
        self._logins: dict[tuple[str, str], LoginMethod] = {}
        self._sessions: dict[str, AuthSession] = {}
        self._tokens: dict[str, OneTimeToken] = {}
        self._attempts: dict[str, OAuthAttempt] = {}
        self._legacy: dict[tuple[str, str], LegacyLink] = {}
        self._steps: dict[OwnerId, set[str]] = {}

    def _require_owner(self, owner_id: OwnerId) -> Owner:
        """取主人（调用方已持锁）；不存在抛 ``NotFoundError``。"""
        o = self._owners.get(owner_id)
        if o is None:
            raise NotFoundError("主人不存在")
        return o

    def _add_login(self, login: LoginMethod) -> None:
        """加登录方式（调用方已持锁）；撞了抛 ``LoginTaken``。"""
        key = (login.kind, login.subject)
        if key in self._logins:
            raise LoginTaken("这个登录方式已被占用")
        self._logins[key] = login

    async def create_owner(self, owner: Owner, login: LoginMethod | None) -> None:
        """建主人与首个登录方式，撞了则什么都不留。"""
        async with self._lock:
            if owner.owner_id in self._owners:
                raise ConflictError("主人已存在")
            if login is not None:
                self._add_login(login)
            self._owners[owner.owner_id] = owner

    async def get_owner(self, owner_id: OwnerId) -> Owner | None:
        """按 id 取主人。"""
        async with self._lock:
            return self._owners.get(owner_id)

    async def create_organization(self, owner_id: OwnerId, *, now: datetime) -> Owner:
        """建一位组织主人（无登录方式）；id 已存在抛 ``ConflictError``。"""
        org = Owner(owner_id, "active", now, kind="organization")
        await self.create_owner(org, None)
        return org

    async def set_status(self, owner_id: OwnerId, status: OwnerStatus) -> None:
        """改主人状态；主人不存在抛 ``NotFoundError``。"""
        async with self._lock:
            o = self._require_owner(owner_id)
            self._owners[owner_id] = Owner(
                o.owner_id, status, o.created_at, o.erased_at, o.kind)

    async def owners_with_status(self, status: OwnerStatus) -> list[OwnerId]:
        """某状态的主人，按 id 升序。"""
        async with self._lock:
            return sorted(i for i, o in self._owners.items() if o.status == status)

    async def has_owner(self) -> bool:
        """有活跃或注销中的主人吗。"""
        async with self._lock:
            return any(o.status in ("active", "erasing") for o in self._owners.values())

    def _drop_rows(self, owner_id: OwnerId, *, keep_legacy: bool = False) -> None:
        """删主人在从表里的行（调用方已持锁）；``keep_legacy`` 时留下旧对应。"""
        self._logins = {k: v for k, v in self._logins.items() if v.owner_id != owner_id}
        self._sessions = {k: v for k, v in self._sessions.items() if v.owner_id != owner_id}
        self._tokens = {k: v for k, v in self._tokens.items() if v.owner_id != owner_id}
        self._attempts = {k: v for k, v in self._attempts.items()
                          if v.link_owner_id != owner_id}
        if not keep_legacy:
            self._legacy = {k: v for k, v in self._legacy.items() if v.owner_id != owner_id}
        self._steps.pop(owner_id, None)

    async def delete_owner(self, owner_id: OwnerId) -> None:
        """删主人及其全部行。"""
        async with self._lock:
            self._drop_rows(owner_id)
            self._owners.pop(owner_id, None)

    async def tombstone(self, owner_id: OwnerId, erased_at: datetime) -> None:
        """清空从表（旧对应留下），主人行改成墓碑；主人不存在抛 ``NotFoundError``。"""
        async with self._lock:
            self._require_owner(owner_id)
            self._drop_rows(owner_id, keep_legacy=True)
            kind = self._owners[owner_id].kind
            self._owners[owner_id] = Owner(owner_id, "erased", None, erased_at, kind)

    async def find_login(self, kind: LoginKind, subject: str) -> LoginMethod | None:
        """按种类与标识找登录方式。"""
        async with self._lock:
            return self._logins.get((kind, subject))

    async def logins(self, owner_id: OwnerId) -> list[LoginMethod]:
        """主人的登录方式。"""
        async with self._lock:
            found = [x for x in self._logins.values() if x.owner_id == owner_id]
        return sorted(found, key=lambda x: (x.created_at, x.kind))

    async def add_login(self, login: LoginMethod) -> None:
        """加登录方式。"""
        async with self._lock:
            self._require_owner(login.owner_id)
            self._add_login(login)

    async def update_login(self, login: LoginMethod) -> None:
        """只改验证时间与邮箱；不存在或主人对不上抛 ``NotFoundError``。"""
        async with self._lock:
            key = (login.kind, login.subject)
            cur = self._logins.get(key)
            if cur is None or cur.owner_id != login.owner_id:
                raise NotFoundError("登录方式不存在")
            self._logins[key] = replace(cur, verified_at=login.verified_at, email=login.email)

    def _require_login(self, kind: LoginKind, subject: str) -> LoginMethod:
        """取登录方式（调用方已持锁）；不存在抛 ``NotFoundError``。"""
        cur = self._logins.get((kind, subject))
        if cur is None:
            raise NotFoundError("登录方式不存在")
        return cur

    async def record_login_failure(self, kind: LoginKind, subject: str, *, now: datetime,
                                   threshold: int, lock_for: timedelta) -> None:
        """计数加一；到阈值锁定并清零。"""
        async with self._lock:
            cur = self._require_login(kind, subject)
            failures = cur.failed_count + 1
            if failures >= threshold:
                updated = replace(cur, failed_count=0, locked_until=now + lock_for)
            else:
                updated = replace(cur, failed_count=failures)
            self._logins[(kind, subject)] = updated

    async def reset_login_failures(self, kind: LoginKind, subject: str) -> None:
        """清失败计数与锁定。"""
        async with self._lock:
            cur = self._require_login(kind, subject)
            self._logins[(kind, subject)] = replace(cur, failed_count=0, locked_until=None)

    async def replace_password_hash(self, kind: LoginKind, subject: str, *, new_hash: str,
                                    expected_old: str | None) -> bool:
        """换摘要；给了 ``expected_old`` 而库里不等于它就不换。"""
        async with self._lock:
            cur = self._logins.get((kind, subject))
            if cur is None or (expected_old is not None and cur.password_hash != expected_old):
                return False
            self._logins[(kind, subject)] = replace(cur, password_hash=new_hash)
            return True

    async def remove_login(self, owner_id: OwnerId, kind: LoginKind, subject: str) -> bool:
        """删登录方式。"""
        async with self._lock:
            cur = self._logins.get((kind, subject))
            if cur is None or cur.owner_id != owner_id:
                return False
            del self._logins[(kind, subject)]
            return True

    async def create_session(self, s: AuthSession) -> None:
        """建会话。"""
        async with self._lock:
            self._require_owner(s.owner_id)
            self._sessions[s.token_hash] = s

    async def session(self, token_hash: str, now: datetime) -> tuple[AuthSession, Owner] | None:
        """联查会话与主人，过期不返回。"""
        async with self._lock:
            s = self._sessions.get(token_hash)
            if s is None or s.expires_at <= now:
                return None
            owner = self._owners.get(s.owner_id)
            return None if owner is None else (s, owner)

    async def touch_session(self, token_hash: str, at: datetime) -> bool:
        """更新最近使用时间；会话已不在返回 ``False``（并发注销是正常情形）。"""
        async with self._lock:
            s = self._sessions.get(token_hash)
            if s is None:
                return False
            self._sessions[token_hash] = replace(s, last_seen_at=at)
            return True

    async def delete_session(self, token_hash: str) -> bool:
        """删一条会话。"""
        async with self._lock:
            return self._sessions.pop(token_hash, None) is not None

    async def delete_sessions(self, owner_id: OwnerId, *, keep: str | None = None) -> int:
        """删主人的会话，可留一条。"""
        async with self._lock:
            gone = [h for h, s in self._sessions.items()
                    if s.owner_id == owner_id and h != keep]
            for h in gone:
                del self._sessions[h]
            return len(gone)

    async def sessions(self, owner_id: OwnerId, now: datetime) -> list[AuthSession]:
        """未过期的会话，按创建时间倒序。"""
        async with self._lock:
            live = [s for s in self._sessions.values()
                    if s.owner_id == owner_id and s.expires_at > now]
        return sorted(live, key=lambda s: s.created_at, reverse=True)

    async def put_token(self, t: OneTimeToken) -> None:
        """存令牌。"""
        async with self._lock:
            if t.owner_id is not None:
                self._require_owner(t.owner_id)
            self._tokens[t.token_hash] = replace(t, payload=copy.deepcopy(dict(t.payload)))

    async def take_token(
        self, token_hash: str, purpose: TokenPurpose, now: datetime,
    ) -> OneTimeToken | None:
        """原子地取并删；目的不对保留，过期则删掉。"""
        async with self._lock:
            t = self._tokens.get(token_hash)
            if t is None or t.purpose != purpose:
                return None
            del self._tokens[token_hash]
            if t.expires_at <= now:
                return None
            return replace(t, payload=copy.deepcopy(dict(t.payload)))

    async def delete_tokens(
        self, *, owner_id: OwnerId | None = None, email: str | None = None,
        purpose: TokenPurpose,
    ) -> int:
        """按主人与邮箱（都给取 AND）删某目的的令牌；都不给抛 ``ValueError``。"""
        if owner_id is None and email is None:
            raise ValueError("delete_tokens 要给 owner_id 或 email")
        async with self._lock:
            gone = [h for h, t in self._tokens.items() if t.purpose == purpose
                    and (owner_id is None or t.owner_id == owner_id)
                    and (email is None or t.email == email)]
            for h in gone:
                del self._tokens[h]
            return len(gone)

    async def put_attempt(self, a: OAuthAttempt) -> None:
        """存 OAuth 尝试。"""
        async with self._lock:
            self._attempts[a.state_hash] = a

    async def take_attempt(self, state_hash: str, now: datetime) -> OAuthAttempt | None:
        """原子地取并删；过期返回 ``None``。"""
        async with self._lock:
            a = self._attempts.pop(state_hash, None)
            return None if a is None or a.expires_at <= now else a

    async def link_legacy(self, link: LegacyLink, at: datetime) -> bool:
        """记旧对应；已有则不改。"""
        async with self._lock:
            self._require_owner(link.owner_id)
            key = (link.tenant_id, link.user_id)
            if key in self._legacy:
                return False
            self._legacy[key] = link
            return True

    async def legacy_link(self, tenant_id: str, user_id: str) -> LegacyLink | None:
        """按旧租户与员工找对应。"""
        async with self._lock:
            return self._legacy.get((tenant_id, user_id))

    async def legacy_links(self, owner_id: OwnerId) -> list[LegacyLink]:
        """主人名下的旧对应，按旧租户、员工排。"""
        async with self._lock:
            found = [x for x in self._legacy.values() if x.owner_id == owner_id]
        return sorted(found, key=lambda x: (x.tenant_id, x.user_id))

    async def legacy_count(self) -> int:
        """旧对应总数。"""
        async with self._lock:
            return len(self._legacy)

    async def erasure_done(self, owner_id: OwnerId) -> frozenset[str]:
        """已完成的注销步骤。"""
        async with self._lock:
            return frozenset(self._steps.get(owner_id, ()))

    async def mark_erasure_step(self, owner_id: OwnerId, step: str, at: datetime) -> None:
        """标记完成一步。"""
        async with self._lock:
            self._steps.setdefault(owner_id, set()).add(step)

    async def purge_expired(self, now: datetime) -> int:
        """清过期的会话、令牌、OAuth 尝试。"""
        async with self._lock:
            n = 0
            for table in (self._sessions, self._tokens, self._attempts):
                gone = [h for h, v in table.items() if v.expires_at <= now]
                for h in gone:
                    del table[h]
                n += len(gone)
            return n


__all__ = ["MemoryOwnerDirectory"]
