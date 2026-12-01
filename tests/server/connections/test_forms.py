"""六条命令与一条查询的测试：经 InMemoryCommandBus(TableGate)，撤回经 FakeUndo。"""

from __future__ import annotations

import json
from typing import TYPE_CHECKING, Any

import pytest

from server.contexts.connections.adapters.documents import ATTEMPTS
from server.contexts.connections.forms import command_specs
from server.kernel.errors import NotFoundError
from server.kernel.gate.ports import EffectClass, Origin
from server.kernel.scope import EXTERNAL_LABEL, Actor
from tests.fakes.scope import scope_for
from tests.server.connections.conftest import state_of

if TYPE_CHECKING:
    from tests.server.connections.conftest import Env

A = scope_for("own_a")
BUTLER = scope_for("own_a", Actor("butler", "butler"))
COMMANDS = ("connect", "complete", "disconnect", "set_capability", "set_primary", "set_search")
EXTERNAL = {"labels": (EXTERNAL_LABEL,), "origin": Origin.EXTERNAL_DERIVED}


async def _connected(env: Env, provider: str = "google") -> str:
    """走一遍连接，返回连接 id。"""
    done = await env.world.connect(A, provider)  # type: ignore[arg-type]
    return done.connection_id


def test_all_six_commands_register_with_forms_and_effect(env: Env) -> None:
    """验收 13：六条命令都登记、有表单（栏目 connections、中英）、效应 OWNER_DOMAIN。"""
    zh = {f.command: f for f in env.bus.forms("zh")}
    assert {f.command for f in env.bus.forms("en")} == set(zh)
    assert set(zh) == {f"connections.{c}" for c in COMMANDS}
    for form in zh.values():
        assert form.section == "connections"
    names = {f.name for f in zh["connections.connect"].fields}
    assert names == {"provider", "capabilities"}
    assert {f.name for f in zh["connections.complete"].fields} == {"provider", "code", "state"}
    kinds = {f.name: f.kind for f in zh["connections.set_search"].fields}
    assert kinds["api_key"] == "secret"
    for spec in command_specs(
            flow=lambda: env.world.flow, settings=lambda: env.settings, undo=lambda: env.undo):
        assert spec.effect is EffectClass.OWNER_DOMAIN


async def test_external_labels_denied(env: Env) -> None:
    """验收 12：执行者 butler、外部标签 → 四条命令都 ok=False，数据没动。"""
    cid = await _connected(env)
    before = await env.settings.overview(A)
    cases: list[tuple[str, dict[str, Any]]] = [
        ("set_primary", {"kind": "calendar", "connection_id": None}),
        ("set_search", {"enabled": False}),
        ("disconnect", {"connection_id": cid}),
        ("connect", {"provider": "feishu"}),
    ]
    for name, payload in cases:
        r = await env.bus.dispatch(BUTLER, f"connections.{name}", payload, **EXTERNAL)
        assert r.ok is False, name
    assert await env.settings.overview(A) == before
    assert env.world.google.revoked == []
    # 被拒的 connect 没留下授权尝试，也没留下 verifier
    assert (await env.world.storage.documents.query(A, ATTEMPTS)).items == []
    assert [n for n in await env.world.vault.names("own_a") if n.startswith("conn-att-")] == []
    # complete 带着活的 state 也被拒：对方零次换令牌，已有连接不变
    url = await env.world.flow.start(A, "google", None, browser_hash=None)
    r = await env.bus.dispatch(BUTLER, "connections.complete", {
        "provider": "google", "code": "c", "state": state_of(url)}, **EXTERNAL)
    assert r.ok is False
    assert env.world.google.exchanged == 1  # 只有 _connected 里那一次
    assert await env.settings.overview(A) == before


async def test_set_primary_undo_restores(env: Env) -> None:
    """验收 8：改成另一家立刻生效并发 PrimaryChanged；撤回后回到原来那家。"""
    g = await _connected(env, "google")
    f = await _connected(env, "feishu")
    r = await env.bus.dispatch(A, "connections.set_primary",
                               {"kind": "calendar", "connection_id": f})
    assert r.ok and r.undo is not None
    assert (await env.bus.query(A, "connections.list", {}))["primary"]["calendar"] == f
    ev = await env.world.events(A, "connections.PrimaryChanged")
    assert ev[-1] == {"kind": "calendar", "connection_id": f, "previous": g}
    undone = await env.undo.undo(A, r.undo.undo_id)
    assert undone.ok
    assert (await env.bus.query(A, "connections.list", {}))["primary"]["calendar"] == g


async def test_set_search_undo_keeps_key(env: Env) -> None:
    """填密钥切到 search-key；撤回只回滚选用，密钥连接与密钥还在，结果里没有明文。"""
    r = await env.bus.dispatch(A, "connections.set_search",
                               {"enabled": True, "api_key": "brave-secret-1"})
    assert r.ok and r.undo is not None
    assert "brave-secret-1" not in json.dumps(r.data)
    assert r.data["provider"] == "search-key"
    entry = env.undo.entries[r.undo.undo_id]
    assert entry.inverse == {"enabled": True, "provider": "search-model"}
    assert len(entry.summary) <= 200
    undone = await env.undo.undo(A, r.undo.undo_id)
    assert undone.ok
    view = await env.settings.search_view(A)
    assert view["provider"] == "search-model" and view["key_connection_id"] is not None
    assert await env.settings.search_api_key(A) == "brave-secret-1"
    # 再选 search-key 不用重填密钥
    again = await env.bus.dispatch(A, "connections.set_search",
                                   {"enabled": True, "provider": "search-key"})
    assert again.ok
    # 没有密钥连接时选 search-key：ok=False 带理由
    other = scope_for("own_z")
    bad = await env.bus.dispatch(other, "connections.set_search",
                                 {"enabled": True, "provider": "search-key"})
    assert bad.ok is False and bad.reason


async def test_set_capability_undo_and_needs_authorization(env: Env) -> None:
    """关一类能力可撤回；打开没授权的类 ok=False 带 needs_authorization 与原话。"""
    cid = await _connected(env)
    r = await env.bus.dispatch(A, "connections.set_capability",
                               {"connection_id": cid, "kind": "todo", "enabled": False})
    assert r.ok and r.undo is not None
    caps = {c["kind"]: c for c in (await env.settings.overview(A))["connections"][0][
        "capabilities"]}
    assert caps["todo"]["enabled"] is False
    assert (await env.undo.undo(A, r.undo.undo_id)).ok
    caps = {c["kind"]: c for c in (await env.settings.overview(A))["connections"][0][
        "capabilities"]}
    assert caps["todo"]["enabled"] is True
    bad = await env.bus.dispatch(A, "connections.set_capability",
                                 {"connection_id": cid, "kind": "mail", "enabled": True})
    assert bad.ok is False
    assert bad.data == {"needs_authorization": True}
    assert bad.reason == "这一类还没授权：请先在连接里加上它"
    with pytest.raises(NotFoundError):
        await env.bus.dispatch(A, "connections.set_capability",
                               {"connection_id": "con_nope", "kind": "todo", "enabled": True})


async def test_connect_complete_via_bus(env: Env) -> None:
    """connect 交回授权地址；complete 建连接；disconnect 飞书带 notice。"""
    r = await env.bus.dispatch(A, "connections.connect",
                               {"provider": "feishu", "capabilities": ["mail"]})
    assert r.ok and r.undo is None
    url = r.data["authorize_url"]
    done = await env.bus.dispatch(A, "connections.complete", {
        "provider": "feishu", "code": "c", "state": state_of(url)})
    assert done.ok and done.data["created"] is True
    assert done.data["ask_primary"] == []
    cid = done.data["connection_id"]
    gone = await env.bus.dispatch(A, "connections.disconnect", {"connection_id": cid})
    assert gone.ok and gone.undo is None
    env.world.feishu.revoke_supported = False
    done2 = await env.world.connect(A, "feishu")
    gone2 = await env.bus.dispatch(A, "connections.disconnect",
                                   {"connection_id": done2.connection_id})
    assert gone2.data == {"provider": "feishu", "revoked": False,
                          "notice": "请到飞书里移除玄圃的授权"}


async def test_complete_invalid_attempt_ok_false(env: Env) -> None:
    """state 不存在或已用掉：ok=False 带理由，不抛，对方零次换令牌。"""
    r = await env.bus.dispatch(A, "connections.complete",
                               {"provider": "google", "code": "c", "state": "nope"})
    assert r.ok is False and r.reason
    assert env.world.google.exchanged == 0


async def test_list_has_no_secrets(env: Env) -> None:
    """总览 JSON 里没有 secret_refs、令牌、conn- 字样与 API 密钥。"""
    await _connected(env, "google")
    await env.bus.dispatch(A, "connections.set_search",
                           {"enabled": True, "api_key": "brave-secret-1"})
    text = json.dumps(await env.bus.query(A, "connections.list", {}))
    for needle in ("secret_refs", "conn-", "access", "refresh", "brave-secret-1",
                   "owner_external_ids", "google-access"):
        assert needle not in text, needle
    events = [e.payload for e in await env.world.storage.read(A)]
    assert "brave-secret-1" not in json.dumps(events)


async def test_unconfigured_provider_propagates(env: Env, section_factory: Any) -> None:
    """平台没配这家：ProviderNotConfigured 往上抛（HTTP 层映射 409）。"""
    from server.contexts.connections.application.apps import ProviderNotConfigured

    env.world.apps._section = section_factory(google=None)  # noqa: SLF001
    with pytest.raises(ProviderNotConfigured):
        await env.bus.dispatch(A, "connections.connect", {"provider": "google"})


async def test_google_disconnect_without_revoke_has_notice(env: Env) -> None:
    """Google 撤销没成（对方不支持）也带提示，让主人自己去移除。"""
    env.world.google.revoke_supported = False
    cid = await _connected(env, "google")
    r = await env.bus.dispatch(A, "connections.disconnect", {"connection_id": cid})
    assert r.data == {"provider": "google", "revoked": False,
                      "notice": "请到 Google 账号的安全设置里移除玄圃的访问权限"}


async def test_set_search_bad_input_is_ok_false(env: Env) -> None:
    """空密钥被入参校验拒；给了密钥又选 search-model 交回 ok=False 带理由，不抛。"""
    empty = await env.bus.dispatch(A, "connections.set_search",
                                   {"enabled": True, "api_key": ""})
    assert empty.ok is False and empty.reason
    both = await env.bus.dispatch(A, "connections.set_search", {
        "enabled": True, "provider": "search-model", "api_key": "k"})
    assert both.ok is False and both.reason
    assert (await env.settings.search_view(A))["key_connection_id"] is None


async def test_set_search_key_rotation_restored_on_failure(env: Env) -> None:
    """换密钥时事务失败：保管库里还原成旧值。"""
    await env.settings.set_search(A, enabled=True, provider=None, api_key="old-key")

    async def boom(*args: Any, **kwargs: Any) -> Any:
        """让写搜索设置的事务失败。"""
        raise RuntimeError("事务失败")

    env.settings._write_search = boom  # type: ignore[method-assign]  # noqa: SLF001
    with pytest.raises(RuntimeError):
        await env.settings.set_search(A, enabled=True, provider=None, api_key="new-key")
    assert await env.settings.search_api_key(A) == "old-key"


async def test_turning_off_primary_capability_moves_primary(env: Env) -> None:
    """关掉正本那家的某类能力：正本换给别家（或空），同事务发 PrimaryChanged；撤回只重开能力。"""
    g = await _connected(env, "google")
    f = await _connected(env, "feishu")
    r = await env.bus.dispatch(A, "connections.set_capability",
                               {"connection_id": g, "kind": "calendar", "enabled": False})
    assert r.ok and r.undo is not None
    primary = (await env.settings.overview(A))["primary"]
    assert primary == {"calendar": f, "todo": g, "contact": g}
    ev = await env.world.events(A, "connections.PrimaryChanged")
    assert ev[-1] == {"kind": "calendar", "connection_id": f, "previous": g}
    await env.bus.dispatch(A, "connections.set_capability",
                           {"connection_id": f, "kind": "calendar", "enabled": False})
    assert (await env.settings.overview(A))["primary"]["calendar"] is None
    assert (await env.undo.undo(A, r.undo.undo_id)).ok
    caps = {c["kind"]: c["enabled"] for c in (await env.settings.overview(A))[
        "connections"][0]["capabilities"]}
    assert caps["calendar"] is True
    assert (await env.settings.overview(A))["primary"]["calendar"] is None
