"""连接设置的测试：断开、正本顺位、搜索回退、撤销失败不挡断开。"""

from __future__ import annotations

from typing import TYPE_CHECKING, Any

import pytest

from plugins.connections._common.errors import SourceUnavailable
from server.contexts.connections.adapters.documents import ConnectionDocuments
from server.contexts.connections.domain.models import NeedsAuthorization
from server.contexts.connections.domain.rules import secret_name
from server.kernel.connectors.sources import SearchUnavailable
from server.kernel.errors import InvalidRequestError, NotFoundError
from tests.fakes.scope import scope_for

if TYPE_CHECKING:
    from tests.server.connections.conftest import Env

A, B = scope_for("own_a"), scope_for("own_b")
DOCS = ConnectionDocuments()


async def test_disconnect_revokes_once_and_lists_empty(env: Env) -> None:
    """验收 1 后半：断开撤销一次、令牌删光、总览为空、发 ConnectionRemoved。"""
    w, s = env.world, env.settings
    done = await w.connect(A, "google")
    out = await s.disconnect(A, done.connection_id)
    assert (out.provider, out.revoked) == ("google", True)
    assert len(w.google.revoked) == 1
    assert [n for n in await w.vault.names("own_a") if n.startswith("conn-")] == []
    ov = await s.overview(A)
    assert ov["connections"] == []
    assert ov["primary"] == {"calendar": None, "todo": None, "contact": None}
    removed = await w.events(A, "connections.ConnectionRemoved")
    assert removed == [{"connection_id": done.connection_id, "provider": "google",
                        "revoked": True}]
    with pytest.raises(NotFoundError):
        await s.disconnect(A, done.connection_id)


async def test_disconnect_primary_falls_back(env: Env) -> None:
    """验收 9：正本那家断开后换成余下一家，发 PrimaryChanged。"""
    w, s = env.world, env.settings
    g = await w.connect(A, "google")
    f = await w.connect(A, "feishu")
    assert (await s.overview(A))["primary"]["calendar"] == g.connection_id
    await s.disconnect(A, g.connection_id)
    assert (await s.overview(A))["primary"] == {
        "calendar": f.connection_id, "todo": f.connection_id, "contact": f.connection_id}
    changed = await w.events(A, "connections.PrimaryChanged")
    assert {"kind": "calendar", "connection_id": f.connection_id,
            "previous": g.connection_id} in changed


async def test_disconnect_only_primary_and_search_key(env: Env) -> None:
    """Review Focus 5：唯一的正本断开变 None；断开搜索密钥回到 search-model；不留孤儿密钥。"""
    w, s = env.world, env.settings
    g = await w.connect(A, "google")
    await s.set_search(A, enabled=True, provider=None, api_key="brave-key-1")
    key_id = (await s.search_view(A))["key_connection_id"]
    assert key_id is not None
    await s.disconnect(A, key_id)
    assert (await s.search_view(A)) == {"enabled": True, "provider": "search-model",
                                        "key_connection_id": None}
    sc = await w.events(A, "connections.SearchChanged")
    assert sc[-1] == {"enabled": True, "provider": "search-model"}
    await s.disconnect(A, g.connection_id)
    assert (await s.overview(A))["primary"] == {"calendar": None, "todo": None,
                                                "contact": None}
    changed = await w.events(A, "connections.PrimaryChanged")
    assert changed[-1]["connection_id"] is None
    assert await w.vault.names("own_a") == []


async def test_disconnect_revoke_failure_still_removes(env: Env) -> None:
    """撤销遇到对方不可用：revoked=False，本地照删；程序错误照常上抛。"""
    w, s = env.world, env.settings
    done = await w.connect(A, "google")

    async def boom(app: Any, token: str) -> bool:
        """对方不可用。"""
        raise SourceUnavailable("down", retryable=True)

    w.google.revoke = boom  # type: ignore[method-assign]
    out = await s.disconnect(A, done.connection_id)
    assert out.revoked is False
    assert (await s.overview(A))["connections"] == []
    assert await w.vault.names("own_a") == []

    done2 = await w.connect(A, "google")

    async def bug(app: Any, token: str) -> bool:
        """程序错误。"""
        raise KeyError("bug")

    w.google.revoke = bug  # type: ignore[method-assign]
    with pytest.raises(KeyError):
        await s.disconnect(A, done2.connection_id)
    assert len((await s.overview(A))["connections"]) == 1


async def test_set_capability_primary_and_isolation(env: Env) -> None:
    """开关返回原值；没授权抛 NeedsAuthorization；正本要求该类打开；别的主人的连接是 404。"""
    w, s = env.world, env.settings
    g = await w.connect(A, "google")
    assert await s.set_capability(A, g.connection_id, "todo", False) is True
    assert await s.set_capability(A, g.connection_id, "todo", False) is False
    with pytest.raises(NeedsAuthorization):
        await s.set_capability(A, g.connection_id, "mail", True)
    with pytest.raises(InvalidRequestError):
        await s.set_primary(A, "todo", g.connection_id)
    assert await s.set_primary(A, "calendar", None) == g.connection_id
    toggled = await w.events(A, "connections.CapabilityToggled")
    assert toggled == [{"connection_id": g.connection_id, "kind": "todo", "enabled": False}]
    with pytest.raises(NotFoundError):
        await s.set_capability(B, g.connection_id, "todo", True)
    with pytest.raises(NotFoundError):
        await s.disconnect(B, g.connection_id)
    with pytest.raises(NotFoundError):
        await s.set_primary(B, "calendar", g.connection_id)


async def test_set_search_rules_and_api_key(env: Env) -> None:
    """没有密钥连接就选 search-key 被拒；给了密钥进保管库；search_api_key 取得回。"""
    w, s = env.world, env.settings
    with pytest.raises(SearchUnavailable):
        await s.search_api_key(A)
    with pytest.raises(InvalidRequestError):
        await s.set_search(A, enabled=True, provider="search-key", api_key=None)
    with pytest.raises(InvalidRequestError):
        await s.set_search(A, enabled=True, provider="search-model", api_key="k")
    old = await s.set_search(A, enabled=True, provider=None, api_key="brave-key-1")
    assert (old.enabled, old.provider) == (True, "search-model")
    view = await s.search_view(A)
    assert view["provider"] == "search-key"
    assert await s.search_api_key(A) == "brave-key-1"
    await s.set_search(A, enabled=True, provider=None, api_key="brave-key-2")
    assert await s.search_api_key(A) == "brave-key-2"
    assert len((await s.overview(A))["connections"]) == 1
    name = secret_name(view["key_connection_id"], "apikey")
    await w.vault.delete("own_a", name)
    with pytest.raises(SearchUnavailable):
        await s.search_api_key(A)
