"""主人目录的契约套件：内存、SQLite、Postgres 三份实现共用，只依赖两个抽象钩子。"""

from __future__ import annotations

import asyncio
from dataclasses import replace
from datetime import UTC, datetime, timedelta
from typing import TYPE_CHECKING

import pytest
import pytest_asyncio

from server.kernel.errors import ConflictError, NotFoundError
from server.kernel.export import LegacyLink
from server.kernel.owner.directory import LoginTaken, OwnerDirectory
from server.kernel.owner.domain import (
    AuthSession,
    LoginKind,
    LoginMethod,
    OAuthAttempt,
    OneTimeToken,
    Owner,
    TokenPurpose,
)
from server.kernel.scope import OwnerId, new_owner_id

if TYPE_CHECKING:
    from collections.abc import AsyncIterator

T0 = datetime(2026, 12, 1, 9, tzinfo=UTC)
H = timedelta(hours=1)
MIN = timedelta(minutes=1)


def mk_owner(owner_id: OwnerId | None = None) -> Owner:
    """造一位活跃主人。"""
    return Owner(owner_id or new_owner_id(), "active", T0)


def mk_login(owner: Owner, subject: str = "me@example.com", kind: LoginKind = "password") -> LoginMethod:
    """造一条登录方式。"""
    return LoginMethod(
        owner.owner_id, kind, subject, T0,
        password_hash="h" if kind == "password" else None,
        email=subject, created_at=T0,
    )


def mk_session(owner: Owner, h: str, *, expires: datetime | None = None,
               created: datetime = T0) -> AuthSession:
    """造一条会话。"""
    return AuthSession(h, owner.owner_id, "web", created, expires or T0 + 30 * 24 * H, created)


def mk_token(h: str, expires: datetime, purpose: TokenPurpose = "verify_email") -> OneTimeToken:
    """造一张一次性令牌。"""
    return OneTimeToken(h, purpose, expires, email="me@example.com",
                        payload={"name": "我"})


def mk_attempt(h: str, expires: datetime) -> OAuthAttempt:
    """造一个 OAuth 尝试。"""
    return OAuthAttempt(h, "google", "verifier", "nonce", "login", "/", expires)


class DirectoryContract:
    """目录契约；子类实现 ``make_directory`` 与 ``close_directory``。"""

    async def make_directory(self) -> OwnerDirectory:
        """造一个全新的空目录。"""
        raise NotImplementedError

    async def close_directory(self, d: OwnerDirectory) -> None:
        """释放目录。"""
        raise NotImplementedError

    @pytest_asyncio.fixture
    async def directory(self) -> AsyncIterator[OwnerDirectory]:
        """每个用例一个新目录。"""
        d = await self.make_directory()
        try:
            yield d
        finally:
            await self.close_directory(d)

    async def test_create_owner_without_login(self, directory: OwnerDirectory) -> None:
        """没有登录方式的主人（旧数据迁来）也能建。"""
        o = mk_owner()
        await directory.create_owner(o, None)
        assert await directory.logins(o.owner_id) == []
        assert await directory.get_owner(o.owner_id) == o

    async def test_create_and_get_owner(self, directory: OwnerDirectory) -> None:
        """建主人带口令登录方式，读回一致。"""
        o = mk_owner()
        login = mk_login(o)
        assert not await directory.has_owner()
        await directory.create_owner(o, login)
        assert await directory.get_owner(o.owner_id) == o
        found = await directory.find_login("password", "me@example.com")
        assert found is not None and found.owner_id == o.owner_id
        assert found == login
        assert await directory.has_owner()
        assert await directory.owners_with_status("active") == [o.owner_id]

    async def test_login_subject_is_globally_unique(self, directory: OwnerDirectory) -> None:
        """同一 (kind, subject) 全局唯一，撞了回滚整个事务。"""
        a, b = mk_owner(), mk_owner()
        await directory.create_owner(a, mk_login(a))
        with pytest.raises(LoginTaken) as exc:
            await directory.create_owner(b, mk_login(b))
        assert isinstance(exc.value, ConflictError)
        assert exc.value.code == "login_taken"
        assert await directory.get_owner(b.owner_id) is None
        await directory.create_owner(b, None)
        with pytest.raises(LoginTaken):
            await directory.add_login(mk_login(b))

    async def test_session_join_and_expiry(self, directory: OwnerDirectory) -> None:
        """会话联查回主人；到期即不返回；状态变更立刻可见。"""
        o = mk_owner()
        await directory.create_owner(o, mk_login(o))
        s = mk_session(o, "h1")
        await directory.create_session(s)
        assert await directory.session("h1", T0) == (s, o)
        assert await directory.session("h1", s.expires_at) is None
        assert await directory.session("nope", T0) is None
        await directory.set_status(o.owner_id, "erasing")
        got = await directory.session("h1", T0)
        assert got is not None and got[1].status == "erasing"
        assert await directory.has_owner()
        assert await directory.touch_session("h1", T0 + H) is True
        assert await directory.touch_session("nope", T0 + H) is False
        got = await directory.session("h1", T0)
        assert got is not None and got[0].last_seen_at == T0 + H
        assert [x.token_hash for x in await directory.sessions(o.owner_id, T0)] == ["h1"]

    async def test_delete_sessions_keeps_one(self, directory: OwnerDirectory) -> None:
        """删其余会话时保留指定的一条。"""
        o = mk_owner()
        await directory.create_owner(o, None)
        for i, h in enumerate(("h1", "h2", "h3")):
            await directory.create_session(mk_session(o, h, created=T0 + i * H))
        listed = await directory.sessions(o.owner_id, T0)
        assert [s.token_hash for s in listed] == ["h3", "h2", "h1"]
        assert await directory.delete_sessions(o.owner_id, keep="h1") == 2
        assert [s.token_hash for s in await directory.sessions(o.owner_id, T0)] == ["h1"]
        assert await directory.delete_session("h1") is True
        assert await directory.delete_session("h1") is False
        await directory.create_session(mk_session(o, "h4"))
        assert await directory.delete_sessions(o.owner_id) == 1

    async def test_take_token_is_once_and_expires(self, directory: OwnerDirectory) -> None:
        """令牌兑现即删；过期回 None；目的不对回 None 且令牌还在。"""
        await directory.put_token(mk_token("t1", T0 + H))
        assert await directory.take_token("t1", "reset_password", T0) is None
        got = await directory.take_token("t1", "verify_email", T0)
        assert got is not None and got.payload == {"name": "我"}
        assert await directory.take_token("t1", "verify_email", T0) is None
        await directory.put_token(mk_token("t2", T0 + H))
        assert await directory.take_token("t2", "verify_email", T0 + H) is None
        assert await directory.take_token("t2", "verify_email", T0) is None

    async def test_take_token_concurrently_once(self, directory: OwnerDirectory) -> None:
        """并发兑现同一张令牌，恰好一次成功。"""
        await directory.put_token(mk_token("t1", T0 + H))
        results = await asyncio.gather(
            *(directory.take_token("t1", "verify_email", T0) for _ in range(5)))
        assert sum(r is not None for r in results) == 1

    async def test_delete_tokens(self, directory: OwnerDirectory) -> None:
        """按邮箱或主人批量删某目的的令牌。"""
        await directory.put_token(mk_token("t1", T0 + H))
        await directory.put_token(mk_token("t2", T0 + H, "reset_password"))
        assert await directory.delete_tokens(email="me@example.com", purpose="verify_email") == 1
        assert await directory.take_token("t2", "reset_password", T0) is not None

    async def test_take_attempt_once_and_expiry(self, directory: OwnerDirectory) -> None:
        """OAuth 尝试一次性、会过期，并发只有一个成功。"""
        await directory.put_attempt(mk_attempt("a1", T0 + H))
        got = await directory.take_attempt("a1", T0)
        assert got is not None and got.code_verifier == "verifier"
        assert await directory.take_attempt("a1", T0) is None
        await directory.put_attempt(mk_attempt("a2", T0 + H))
        assert await directory.take_attempt("a2", T0 + H) is None
        await directory.put_attempt(mk_attempt("a3", T0 + H))
        results = await asyncio.gather(*(directory.take_attempt("a3", T0) for _ in range(5)))
        assert sum(r is not None for r in results) == 1

    async def test_legacy_link_idempotent(self, directory: OwnerDirectory) -> None:
        """同一 (tenant, user) 只对应一次，再次不改。"""
        a, b = mk_owner(), mk_owner()
        await directory.create_owner(a, None)
        await directory.create_owner(b, None)
        link = LegacyLink(a.owner_id, "t1", "u1")
        assert await directory.link_legacy(link, T0) is True
        assert await directory.link_legacy(LegacyLink(b.owner_id, "t1", "u1"), T0) is False
        assert await directory.legacy_count() == 1
        assert await directory.legacy_links(a.owner_id) == [link]
        assert await directory.legacy_links(b.owner_id) == []
        assert await directory.legacy_link("t1", "u1") == link
        assert await directory.legacy_link("t1", "u2") is None

    async def test_erasure_progress_and_tombstone(self, directory: OwnerDirectory) -> None:
        """注销进度可重复标记；墓碑清掉其余表（旧对应除外），不碰别人。"""
        a, b = mk_owner(), mk_owner()
        await directory.create_owner(a, mk_login(a))
        await directory.create_owner(b, mk_login(b, "b@example.com"))
        await directory.create_session(mk_session(a, "ha"))
        await directory.create_session(mk_session(b, "hb"))
        await directory.link_legacy(LegacyLink(a.owner_id, "t1", "u1"), T0)
        await directory.put_token(
            OneTimeToken("ta", "reset_password", T0 + H, owner_id=a.owner_id))
        await directory.mark_erasure_step(a.owner_id, "a", T0)
        await directory.mark_erasure_step(a.owner_id, "b", T0)
        await directory.mark_erasure_step(a.owner_id, "b", T0)
        await directory.mark_erasure_step(b.owner_id, "x", T0)
        assert await directory.erasure_done(a.owner_id) == frozenset({"a", "b"})
        await directory.set_status(a.owner_id, "erasing")
        assert await directory.owners_with_status("erasing") == [a.owner_id]
        await directory.tombstone(a.owner_id, T0)
        got = await directory.get_owner(a.owner_id)
        assert got is not None
        assert got.status == "erased" and got.created_at is None and got.erased_at == T0
        assert await directory.logins(a.owner_id) == []
        assert await directory.find_login("password", "me@example.com") is None
        assert await directory.sessions(a.owner_id, T0) == []
        assert await directory.session("ha", T0) is None
        # 旧对应只含不透明的租户与员工 id，墓碑保留它，防止回填把已注销的主人再建出来
        assert await directory.legacy_links(a.owner_id) == [LegacyLink(a.owner_id, "t1", "u1")]
        assert await directory.legacy_link("t1", "u1") is not None
        assert await directory.erasure_done(a.owner_id) == frozenset()
        assert await directory.take_token("ta", "reset_password", T0) is None
        assert await directory.get_owner(b.owner_id) == b
        assert len(await directory.logins(b.owner_id)) == 1
        assert await directory.session("hb", T0) is not None
        assert await directory.erasure_done(b.owner_id) == frozenset({"x"})

    async def test_update_login_and_remove(self, directory: OwnerDirectory) -> None:
        """update_login 只改验证时间与邮箱（摘要、计数、锁定不动）；删除返回是否真删了。"""
        o = mk_owner()
        login = mk_login(o)
        await directory.create_owner(o, login)
        changed = LoginMethod(
            login.owner_id, login.kind, login.subject, T0 + H,
            password_hash="h2", email="new@example.com", failed_count=3,
            locked_until=T0 + H, created_at=login.created_at)
        await directory.update_login(changed)
        assert await directory.find_login("password", "me@example.com") == replace(
            login, verified_at=T0 + H, email="new@example.com")
        assert await directory.remove_login(o.owner_id, "password", "me@example.com") is True
        assert await directory.remove_login(o.owner_id, "password", "me@example.com") is False

    async def test_purge_expired(self, directory: OwnerDirectory) -> None:
        """清理只删过期的会话、令牌、OAuth 尝试。"""
        o = mk_owner()
        await directory.create_owner(o, None)
        await directory.create_session(mk_session(o, "old", expires=T0 - H))
        await directory.create_session(mk_session(o, "new"))
        await directory.put_token(mk_token("told", T0 - H))
        await directory.put_token(mk_token("tnew", T0 + H))
        await directory.put_attempt(mk_attempt("aold", T0 - H))
        await directory.put_attempt(mk_attempt("anew", T0 + H))
        assert await directory.purge_expired(T0) == 3
        assert await directory.session("new", T0) is not None
        assert await directory.take_token("tnew", "verify_email", T0) is not None
        assert await directory.take_attempt("anew", T0) is not None

    async def test_delete_owner_removes_everything(self, directory: OwnerDirectory) -> None:
        """注册补偿：删主人连带它的行，登录方式可再被占用。"""
        a, b = mk_owner(), mk_owner()
        await directory.create_owner(a, mk_login(a))
        await directory.create_session(mk_session(a, "ha"))
        await directory.delete_owner(a.owner_id)
        assert await directory.get_owner(a.owner_id) is None
        assert await directory.find_login("password", "me@example.com") is None
        assert await directory.session("ha", T0) is None
        await directory.create_owner(b, mk_login(b))
        assert (await directory.find_login("password", "me@example.com")) is not None

    async def test_missing_rows_raise_not_found(self, directory: OwnerDirectory) -> None:
        """对不存在的主人或登录方式的写入抛 NotFoundError，且不凭空造行。"""
        ghost = mk_owner()
        with pytest.raises(NotFoundError):
            await directory.set_status(ghost.owner_id, "erasing")
        with pytest.raises(NotFoundError):
            await directory.tombstone(ghost.owner_id, T0)
        assert await directory.get_owner(ghost.owner_id) is None
        with pytest.raises(NotFoundError):
            await directory.update_login(mk_login(ghost))
        with pytest.raises(NotFoundError):
            await directory.add_login(mk_login(ghost))
        with pytest.raises(NotFoundError):
            await directory.create_session(mk_session(ghost, "h"))
        with pytest.raises(NotFoundError):
            await directory.put_token(
                OneTimeToken("t", "reset_password", T0 + H, owner_id=ghost.owner_id))
        with pytest.raises(NotFoundError):
            await directory.link_legacy(LegacyLink(ghost.owner_id, "t1", "u1"), T0)
        assert await directory.legacy_count() == 0
        assert await directory.find_login("password", "me@example.com") is None

    async def test_update_login_cannot_change_owner(self, directory: OwnerDirectory) -> None:
        """update_login 不能把登录方式挪给别的主人。"""
        a, b = mk_owner(), mk_owner()
        await directory.create_owner(a, mk_login(a))
        await directory.create_owner(b, None)
        with pytest.raises(NotFoundError):
            await directory.update_login(mk_login(b))
        found = await directory.find_login("password", "me@example.com")
        assert found is not None and found.owner_id == a.owner_id

    async def test_create_owner_duplicate_id_conflicts(self, directory: OwnerDirectory) -> None:
        """同一 owner_id 再建抛 ConflictError（不是 LoginTaken），什么都不写。"""
        a = mk_owner()
        await directory.create_owner(a, None)
        with pytest.raises(ConflictError) as exc:
            await directory.create_owner(a, mk_login(a))
        assert not isinstance(exc.value, LoginTaken)
        assert await directory.find_login("password", "me@example.com") is None

    async def test_delete_tokens_and_semantics(self, directory: OwnerDirectory) -> None:
        """owner_id 与 email 同给时取交集；都不给是程序错误。"""
        a, b = mk_owner(), mk_owner()
        await directory.create_owner(a, None)
        await directory.create_owner(b, None)
        for h, o in (("t1", a), ("t2", b)):
            await directory.put_token(OneTimeToken(
                h, "reset_password", T0 + H, email="me@example.com", owner_id=o.owner_id))
        with pytest.raises(ValueError):
            await directory.delete_tokens(purpose="reset_password")
        assert await directory.delete_tokens(
            owner_id=a.owner_id, email="other@example.com", purpose="reset_password") == 0
        assert await directory.delete_tokens(
            owner_id=a.owner_id, email="me@example.com", purpose="reset_password") == 1
        assert await directory.take_token("t2", "reset_password", T0) is not None

    async def test_token_payload_is_copied(self, directory: OwnerDirectory) -> None:
        """改调用方手里的 payload 不影响库里存的，取出后改也一样。"""
        payload: dict[str, object] = {"name": {"n": "我"}}
        await directory.put_token(
            OneTimeToken("t1", "verify_email", T0 + H, payload=payload))
        payload["name"] = "被改了"
        got = await directory.take_token("t1", "verify_email", T0)
        assert got is not None and got.payload == {"name": {"n": "我"}}

    async def test_status_queries(self, directory: OwnerDirectory) -> None:
        """只剩已注销的主人时 has_owner 为假；owners_with_status 按 id 升序。"""
        owners = sorted((mk_owner() for _ in range(3)), key=lambda o: o.owner_id)
        for o in reversed(owners):
            await directory.create_owner(o, None)
        assert await directory.owners_with_status("active") == [o.owner_id for o in owners]
        for o in owners:
            await directory.tombstone(o.owner_id, T0)
        assert not await directory.has_owner()
        assert await directory.owners_with_status("erased") == [o.owner_id for o in owners]

    async def test_remove_login_wrong_owner(self, directory: OwnerDirectory) -> None:
        """别的主人不能删这条登录方式。"""
        a, b = mk_owner(), mk_owner()
        await directory.create_owner(a, mk_login(a))
        await directory.create_owner(b, None)
        assert await directory.remove_login(b.owner_id, "password", "me@example.com") is False
        assert await directory.find_login("password", "me@example.com") is not None

    async def test_record_login_failure_locks_at_threshold(
            self, directory: OwnerDirectory) -> None:
        """失败计数逐次加一；到阈值锁定并清零；不碰摘要；登录方式不存在抛 NotFoundError。"""
        o = mk_owner()
        await directory.create_owner(o, mk_login(o))
        for _ in range(4):
            await directory.record_login_failure("password", "me@example.com", now=T0,
                                                 threshold=5, lock_for=15 * MIN)
        got = await directory.find_login("password", "me@example.com")
        assert got is not None and got.failed_count == 4 and got.locked_until is None
        await directory.record_login_failure("password", "me@example.com", now=T0,
                                             threshold=5, lock_for=15 * MIN)
        got = await directory.find_login("password", "me@example.com")
        assert got is not None and got.failed_count == 0
        assert got.locked_until == T0 + 15 * MIN and got.password_hash == "h"
        with pytest.raises(NotFoundError):
            await directory.record_login_failure("password", "nobody@example.com", now=T0,
                                                 threshold=5, lock_for=15 * MIN)

    async def test_concurrent_login_failures_not_lost(self, directory: OwnerDirectory) -> None:
        """并发 7 次失败（阈值 5）：一次不丢，结束时已锁定、计数为 2。"""
        o = mk_owner()
        await directory.create_owner(o, mk_login(o))
        await asyncio.gather(*(
            directory.record_login_failure("password", "me@example.com", now=T0, threshold=5,
                                           lock_for=15 * MIN) for _ in range(7)))
        got = await directory.find_login("password", "me@example.com")
        assert got is not None and got.locked_until == T0 + 15 * MIN
        assert got.failed_count == 2

    async def test_reset_login_failures(self, directory: OwnerDirectory) -> None:
        """清计数与锁定，摘要不动；登录方式不存在抛 NotFoundError。"""
        o = mk_owner()
        await directory.create_owner(o, mk_login(o))
        for _ in range(6):
            await directory.record_login_failure("password", "me@example.com", now=T0,
                                                 threshold=5, lock_for=15 * MIN)
        await directory.reset_login_failures("password", "me@example.com")
        got = await directory.find_login("password", "me@example.com")
        assert got is not None and got.failed_count == 0 and got.locked_until is None
        assert got.password_hash == "h"
        with pytest.raises(NotFoundError):
            await directory.reset_login_failures("password", "nobody@example.com")

    async def test_replace_password_hash(self, directory: OwnerDirectory) -> None:
        """有条件的换：旧值对不上回 False 且不改；对得上或无条件都换；不存在回 False。"""
        o = mk_owner()
        await directory.create_owner(o, mk_login(o))
        assert await directory.replace_password_hash(
            "password", "me@example.com", new_hash="h2", expected_old="stale") is False
        got = await directory.find_login("password", "me@example.com")
        assert got is not None and got.password_hash == "h"
        assert await directory.replace_password_hash(
            "password", "me@example.com", new_hash="h2", expected_old="h") is True
        assert await directory.replace_password_hash(
            "password", "me@example.com", new_hash="h3", expected_old=None) is True
        got = await directory.find_login("password", "me@example.com")
        assert got is not None and got.password_hash == "h3" and got.failed_count == 0
        assert await directory.replace_password_hash(
            "password", "nobody@example.com", new_hash="x", expected_old=None) is False


__all__ = ["DirectoryContract"]
