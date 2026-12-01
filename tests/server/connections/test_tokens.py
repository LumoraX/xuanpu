"""令牌服务的测试：缓存到过期、单飞刷新、invalid_grant 转重新授权、轮换、隔离、撤销与遗忘。"""

from __future__ import annotations

from typing import Any

import anyio
import pytest

from plugins.connections._common.grants import Grant
from plugins.connections._common.oauth import InvalidGrant
from server.contexts.connections.adapters.documents import ConnectionDocuments
from server.contexts.connections.domain.models import Connection
from server.contexts.connections.domain.rules import with_capability
from server.kernel.connectors.sources import ReauthRequired, SourceNotConnected
from server.kernel.errors import SecretMissingError
from server.kernel.storage.ports import NotFound
from tests.fakes.scope import scope_for

A, B = scope_for("own_a"), scope_for("own_b")


def _names(cid: str) -> tuple[str, str]:
    """连接的 access 与 refresh 密钥名。"""
    ulid = cid.removeprefix("con_").lower()
    return f"conn-{ulid}-access", f"conn-{ulid}-refresh"


async def _status(world: Any, cid: str) -> tuple[str, Any]:
    """连接的状态与租约。"""
    doc = await world.storage.documents.get(A, "connections.connection", cid)
    return doc.body["status"], doc.body["refresh_lease_until"]


async def test_grant_uses_cached_access_until_expiry(world: Any) -> None:
    """令牌还有效（离过期超过 60 秒）就直接用；进了 60 秒的余量就刷新。"""
    done = await world.connect(A, "google")
    grants = world.tokens.grant_source("google", "calendar")
    g = await grants(A)
    assert isinstance(g, Grant)
    assert (g.connection_id, g.access_token, g.owner_ids, g.account) == (
        done.connection_id, "google-access-1", ("me@x.com",), "me@x.com")
    world.clock.advance(3600 - 61)
    assert (await grants(A)).access_token == "google-access-1"
    assert world.google.refreshed == 0
    world.clock.advance(2)
    assert (await grants(A)).access_token == "google-access-2"
    assert world.google.refreshed == 1
    assert (await grants(A)).access_token == "google-access-2"
    assert world.google.refreshed == 1
    assert await _status(world, done.connection_id) == ("active", None)


async def test_forced_refresh(world: Any) -> None:
    """``refresh=True``（令牌刚被拒）：即使没过期也刷新一次。"""
    await world.connect(A, "google")
    grants = world.tokens.grant_source("google", "calendar")
    assert (await grants(A, refresh=True)).access_token == "google-access-2"
    assert world.google.refreshed == 1


async def test_concurrent_refresh_single_call(world: Any) -> None:
    """两次读同时发现令牌过期：只刷新一次，两边拿到同一个新令牌。"""
    done = await world.connect(A, "google")
    world.clock.advance(3600)
    world.google.refresh_delay = 0.1
    grants = world.tokens.grant_source("google", "calendar")
    got: list[str] = []

    async def one() -> None:
        """取一次授权。"""
        got.append((await grants(A)).access_token)

    async with anyio.create_task_group() as tg:
        tg.start_soon(one)
        tg.start_soon(one)
    assert world.google.refreshed == 1
    assert got == ["google-access-2", "google-access-2"]
    assert await _status(world, done.connection_id) == ("active", None)


async def test_invalid_grant_marks_needs_reauth(world: Any) -> None:
    """刷新遇 invalid_grant：抛 ReauthRequired、连接 needs_reauth、恰好一条事件、再调不再刷新。"""
    done = await world.connect(A, "google")
    world.clock.advance(3600)
    world.google.refresh_error = InvalidGrant()
    grants = world.tokens.grant_source("google", "mail")
    with pytest.raises(ReauthRequired) as info:
        await grants(A)
    assert info.value.connection_id == done.connection_id
    assert await _status(world, done.connection_id) == ("needs_reauth", None)
    events = await world.events(A, "connections.ConnectionNeedsReauth")
    assert events == [{"connection_id": done.connection_id, "provider": "google"}]
    with pytest.raises(ReauthRequired):
        await grants(A)
    with pytest.raises(ReauthRequired):
        await grants(A, refresh=True)
    assert world.google.refreshed == 1
    await world.tokens.mark_needs_reauth(A, done.connection_id)
    assert len(await world.events(A, "connections.ConnectionNeedsReauth")) == 1


async def test_refresh_failure_releases_lease(world: Any) -> None:
    """刷新遇到别的错误：原样往上抛、租约放掉、连接仍 active，下次还能刷新。"""
    done = await world.connect(A, "google")
    world.clock.advance(3600)
    world.google.refresh_error = RuntimeError("network down")
    grants = world.tokens.grant_source("google", "calendar")
    with pytest.raises(RuntimeError):
        await grants(A)
    assert await _status(world, done.connection_id) == ("active", None)
    world.google.refresh_error = None
    assert (await grants(A)).access_token == "google-access-2"


async def test_concurrent_edit_during_refresh_keeps_both(world: Any) -> None:
    """刷新途中别人改了连接文档：刷新照样成功、两边的改动都在、租约放掉，下次不再刷新。"""
    done = await world.connect(A, "google")
    world.clock.advance(3600)
    world.google.refresh_delay = 0.2
    grants = world.tokens.grant_source("google", "calendar")
    docs = ConnectionDocuments()
    got: list[str] = []

    async def take() -> None:
        """取一次授权（会刷新）。"""
        got.append((await grants(A)).access_token)

    async def edit() -> None:
        """刷新途中关掉通讯录（版本号会变）。"""
        await anyio.sleep(0.05)
        async with world.storage.unit_of_work(A) as uow:
            found = await docs.connection(uow.documents, A, done.connection_id)
            assert found is not None and found[0].refresh_lease_until is not None
            conn, version = found
            await docs.put_connection(uow.documents, A, with_capability(conn, "contact", False),
                                      expected_version=version)

    async with anyio.create_task_group() as tg:
        tg.start_soon(take)
        tg.start_soon(edit)
    assert got == ["google-access-2"]
    found = await docs.connection(world.storage.documents, A, done.connection_id)
    assert found is not None
    conn = found[0]
    assert conn.refresh_lease_until is None
    assert conn.access_expires_at is not None and conn.access_expires_at > world.clock()
    assert not next(c for c in conn.capabilities if c.kind == "contact").enabled
    assert (await grants(A)).access_token == "google-access-2"
    assert world.google.refreshed == 1


async def test_cancel_during_refresh_releases_lease(world: Any) -> None:
    """刷新途中被取消：租约照样放掉，下次能直接再刷新。"""
    done = await world.connect(A, "google")
    world.clock.advance(3600)
    world.google.refresh_delay = 1.0
    grants = world.tokens.grant_source("google", "calendar")
    async with anyio.create_task_group() as tg:
        tg.start_soon(grants, A)
        await anyio.sleep(0.05)
        tg.cancel_scope.cancel()
    assert await _status(world, done.connection_id) == ("active", None)
    world.google.refresh_delay = 0.0
    with anyio.fail_after(1):
        assert (await grants(A)).access_token == "google-access-2"


async def test_refresh_rotation_saved(world: Any) -> None:
    """对方给了新的刷新令牌就存新的；没给就留着旧的。"""
    done = await world.connect(A, "google")
    access, refresh = _names(done.connection_id)
    grants = world.tokens.grant_source("google", "calendar")
    await grants(A, refresh=True)
    assert await world.vault.get("own_a", refresh) == "google-refresh-1"
    world.google.rotate_refresh = True
    await grants(A, refresh=True)
    assert await world.vault.get("own_a", refresh) == "google-refresh-3"
    assert await world.vault.get("own_a", access) == "google-access-3"
    doc = await world.storage.documents.get(A, "connections.connection", done.connection_id)
    assert doc.body["secret_refs"] == [access, refresh]


async def test_not_connected_raises_source_not_connected(world: Any) -> None:
    """没连这家：SourceNotConnected，带上种类。"""
    with pytest.raises(SourceNotConnected) as info:
        await world.tokens.grant_source("feishu", "message")(A)
    assert info.value.kind == "message"


async def test_owner_isolation_tokens(world: Any) -> None:
    """A 的连接与令牌，B 拿不到：SourceNotConnected。"""
    done = await world.connect(A, "google")
    with pytest.raises(SourceNotConnected):
        await world.tokens.grant_source("google", "calendar")(B)
    with pytest.raises(NotFound):
        await world.tokens.mark_needs_reauth(B, done.connection_id)
    assert await world.vault.names("own_b") == []


async def test_revoke_and_forget(world: Any) -> None:
    """撤销用刷新令牌；没有刷新令牌用访问令牌；不支持返回 False；遗忘删掉全部密钥。"""
    done = await world.connect(A, "google")
    doc = await world.storage.documents.get(A, "connections.connection", done.connection_id)
    conn = _conn(doc)
    assert await world.tokens.revoke(A, conn) is True
    assert world.google.revoked == ["google-refresh-1"]
    no_refresh = _conn(doc, secret_refs=[_names(done.connection_id)[0]])
    assert await world.tokens.revoke(A, no_refresh) is True
    assert world.google.revoked[-1] == "google-access-1"
    world.google.revoke_supported = False
    assert await world.tokens.revoke(A, conn) is False
    await world.tokens.forget(A, conn)
    assert await world.vault.names("own_a") == []
    with pytest.raises(SecretMissingError):
        await world.vault.get("own_a", _names(done.connection_id)[0])


def _conn(doc: Any, **body: Any) -> Connection:
    """文档还原成连接，可覆盖文档体里的字段。"""
    return Connection.from_body({**doc.body, **body}, id=doc.id)
