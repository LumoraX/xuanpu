"""并发与收尾：断开撞上刷新或重新授权、两个回调同时到、换来令牌却认不出人、注销时没撤成。

这些都是「令牌换来了却留不下」的情形：不能在保管库里留下没有文档指着的令牌，也不能在对方那边
留着一份没人管的授权。
"""

from __future__ import annotations

from typing import TYPE_CHECKING, Any

import anyio
import pytest

from server.contexts.connections.application.export import ConnectionsExportable
from server.contexts.connections.application.oauth import AttemptInvalid
from server.kernel.connectors.sources import SourceNotConnected
from server.kernel.errors import PlatformError
from tests.fakes.scope import scope_for
from tests.server.connections.conftest import state_of

if TYPE_CHECKING:
    from plugins.connections._common.oauth import Identity
    from tests.server.connections.conftest import Env, World

A = scope_for("own_a")


async def _conn_secrets(world: World) -> list[str]:
    """A 名下的连接令牌（不含授权尝试的校验串）。"""
    return [n for n in await world.vault.names("own_a")
            if n.startswith("conn-") and not n.startswith("conn-att-")]


async def _docs(world: World, collection: str) -> list[Any]:
    """A 名下某个集合的全部文档。"""
    return list((await world.storage.documents.query(A, collection)).items)


async def test_refresh_racing_disconnect_leaves_no_tokens(env: Env) -> None:
    """刷新正在对方那里时主人断开：刷新回来不留新令牌，撤销它，调用方收到「没连上」。"""
    w = env.world
    done = await w.connect(A, "google")
    w.clock.advance(3600)
    w.google.refresh_delay = 0.1
    grants = w.tokens.grant_source("google", "calendar")
    outcome: list[BaseException] = []

    async def read() -> None:
        """取授权（会去刷新）。"""
        try:
            await grants(A)
        except SourceNotConnected as exc:
            outcome.append(exc)

    async def cut() -> None:
        """刷新进行中断开。"""
        await anyio.sleep(0.02)
        await env.settings.disconnect(A, done.connection_id)

    async with anyio.create_task_group() as tg:
        tg.start_soon(read)
        tg.start_soon(cut)
    assert len(outcome) == 1
    assert await _conn_secrets(w) == []
    assert await _docs(w, "connections.connection") == []
    assert "google-access-2" in w.google.revoked


async def test_refresh_saved_then_disconnected_cleans_up(env: Env, monkeypatch: Any) -> None:
    """新令牌已写进保管库、放租约时才发现连接被断开：自己删掉并撤销，不留孤儿令牌。"""
    w = env.world
    done = await w.connect(A, "google")
    w.clock.advance(3600)
    real_save = w.tokens.save

    async def save_then_cut(scope: Any, conn: Any, tokens: Any) -> Any:
        """先照常写，再让断开插进来（断开删密钥早于这里的放租约）。"""
        saved = await real_save(scope, conn, tokens)
        monkeypatch.setattr(w.tokens, "save", real_save)
        await env.settings.disconnect(A, done.connection_id)
        await real_save(scope, conn, tokens)  # 刷新那边的写入落在断开删密钥之后
        return saved

    monkeypatch.setattr(w.tokens, "save", save_then_cut)
    with pytest.raises(SourceNotConnected):
        await w.tokens.grant_source("google", "calendar")(A)
    assert await _conn_secrets(w) == []
    assert "google-access-2" in w.google.revoked


async def test_concurrent_callbacks_one_connection(env: Env, monkeypatch: Any) -> None:
    """同一主人同一家两个回调同时到：只有一个连接，另一个合并进去，没有孤儿令牌。"""
    w = env.world
    urls = [await w.flow.start(A, "google", None, browser_hash=None) for _ in range(2)]
    real_save = w.tokens.save

    async def slow_save(scope: Any, conn: Any, tokens: Any) -> Any:
        """写令牌慢一点，让两个回调都在建连接之前读到「还没有」。"""
        await anyio.sleep(0.05)
        return await real_save(scope, conn, tokens)

    monkeypatch.setattr(w.tokens, "save", slow_save)
    results: list[Any] = []

    async def callback(url: str) -> None:
        """回调一次。"""
        results.append(await w.flow.complete(A, "google", code="c", state=state_of(url),
                                             browser_hash=None))

    async with anyio.create_task_group() as tg:
        for url in urls:
            tg.start_soon(callback, url)
    conns = await _docs(w, "connections.connection")
    assert len(conns) == 1
    assert {r.connection_id for r in results} == {conns[0].id}
    assert sorted(r.created for r in results) == [False, True]
    ulid = conns[0].id.removeprefix("con_").lower()
    assert all(n.startswith(f"conn-{ulid}-") for n in await _conn_secrets(w))
    assert len(await w.events(A, "connections.ConnectionAdded")) == 1


async def test_reauth_retries_on_version_bump(env: Env, monkeypatch: Any) -> None:
    """重新授权时连接正好被别处改了（版本变了）：重读重写，授权码不白花，连接回到 active。"""
    w = env.world
    done = await w.connect(A, "google")
    await w.tokens.mark_needs_reauth(A, done.connection_id)
    real_save = w.tokens.save

    async def save_then_bump(scope: Any, conn: Any, tokens: Any) -> Any:
        """写完令牌后，另一处改了一下这个连接。"""
        monkeypatch.setattr(w.tokens, "save", real_save)
        saved = await real_save(scope, conn, tokens)
        await env.settings.set_capability(A, done.connection_id, "contact", False)
        return saved

    monkeypatch.setattr(w.tokens, "save", save_then_bump)
    again = await w.connect(A, "google")
    assert again.connection_id == done.connection_id and not again.created
    doc = (await _docs(w, "connections.connection"))[0]
    assert doc.body["status"] == "active"


async def test_reauth_racing_disconnect_drops_tokens(env: Env, monkeypatch: Any) -> None:
    """重新授权与断开撞上：不复活连接，刚换来的令牌撤销并删掉，请主人重新连接。"""
    w = env.world
    done = await w.connect(A, "google")
    real_save = w.tokens.save

    async def save_then_cut(scope: Any, conn: Any, tokens: Any) -> Any:
        """写完令牌后，断开插进来。"""
        monkeypatch.setattr(w.tokens, "save", real_save)
        saved = await real_save(scope, conn, tokens)
        await env.settings.disconnect(A, done.connection_id)
        await real_save(scope, conn, tokens)  # 重新授权的写入落在断开删密钥之后
        return saved

    monkeypatch.setattr(w.tokens, "save", save_then_cut)
    with pytest.raises(AttemptInvalid):
        await w.connect(A, "google")
    assert await _docs(w, "connections.connection") == []
    assert await _conn_secrets(w) == []
    assert "google-refresh-2" in w.google.revoked


async def test_identity_failure_revokes_new_tokens(world: World, monkeypatch: Any) -> None:
    """换来令牌却认不出是谁：不建连接，向对方撤销这份令牌，错误照常上抛。"""
    async def broken(token: str) -> Identity:
        """对方的用户信息接口不可用。"""
        raise PlatformError("对方不可用")

    monkeypatch.setattr(world.google, "identity", broken)
    with pytest.raises(PlatformError):
        await world.connect(A, "google")
    assert world.google.revoked == ["google-refresh-1"]
    assert await _docs(world, "connections.connection") == []
    assert await _conn_secrets(world) == []


async def test_erase_records_failed_when_not_revoked(env: Env) -> None:
    """注销时对方没撤成（飞书没有撤销接口）：留痕记 failed，不冒充办成；本地照删。"""
    w = env.world
    w.feishu.revoke_supported = False
    await w.connect(A, "feishu")
    settings = env.settings
    erase = ConnectionsExportable(storage=lambda: w.storage, tokens=w.tokens,
                                  gate=lambda: env.gate, settings=settings)
    await erase.erase(A)
    erased = [d for d in env.gate.decisions.values() if d.request.action.endswith(".erase")]
    assert [d.outcome for d in erased] == ["failed"]
    assert await _conn_secrets(w) == []


async def test_reconnect_inside_disconnect_window_is_refused(env: Env, monkeypatch: Any) -> None:
    """断开已把连接标成 revoked、还没删文档时主人重连：不复活它，新令牌撤销，断开照常做完不留令牌。"""
    w = env.world
    done = await w.connect(A, "google")
    real_revoke = env.settings._revoke  # noqa: SLF001 —— 卡在「已标 revoked、还没删」这一刻
    refused: list[AttemptInvalid] = []

    async def reconnect_then_revoke(scope: Any, conn: Any) -> bool:
        """断开撤销之前，重连插进来。"""
        try:
            await w.connect(A, "google")
        except AttemptInvalid as exc:
            refused.append(exc)
        return await real_revoke(scope, conn)

    monkeypatch.setattr(env.settings, "_revoke", reconnect_then_revoke)
    await env.settings.disconnect(A, done.connection_id)
    assert len(refused) == 1
    assert await _docs(w, "connections.connection") == []
    assert await _conn_secrets(w) == []
    assert "google-refresh-2" in w.google.revoked  # 重连换来的那份也撤了
