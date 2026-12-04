"""``ConnectionSearchSwitch``：读网页挂在主人的搜索设置上（契约稿第 8.1 节，开工前评审 R6）。

开关与 ``RoutedWebSearch`` 共用 ``search_route``：``RoutedWebSearch`` 会搜时为真，不搜（设置关着、
选了搜索密钥却没有那条连接）时为假。
"""

from __future__ import annotations

from typing import TYPE_CHECKING

import pytest

from server.composition import Composer, connections, import_event_modules
from server.contexts.connections.adapters.documents import ConnectionDocuments
from server.contexts.connections.application.search import (
    ConnectionSearchSwitch,
    search_route,
)
from server.kernel.config_sections import V2Config
from server.kernel.connectors.web import SearchSwitch
from tests.fakes.scope import scope_for
from tests.server.connections.conftest import v2_config

if TYPE_CHECKING:
    from tests.server.connections.conftest import Env

A = scope_for("own_a")
B = scope_for("own_b")
DOCS = ConnectionDocuments()


def _switch(env: Env) -> ConnectionSearchSwitch:
    """接在这套连接的内存存储上的真开关。"""
    return ConnectionSearchSwitch(lambda: env.world.storage)


async def _drop_key_connection(env: Env) -> None:
    """直接删掉搜索密钥连接文档，留下「选了搜索密钥却没有那条连接」的设置。"""
    storage = env.world.storage
    found = await DOCS.by_provider(storage.documents, A, "search-key")
    assert found is not None
    conn, version = found
    async with storage.unit_of_work(A) as uow:
        await DOCS.delete_connection(uow.documents, A, conn.id, expected_version=version)


async def test_on_by_default(env: Env) -> None:
    """没有设置文档：缺省走模型自带的搜索，开关为真。"""
    assert await _switch(env).is_on(A) is True
    assert await search_route(env.world.storage, A) == "model"


async def test_off_when_search_disabled(env: Env) -> None:
    """主人把搜索关了（``set_search{enabled: false}``）→ 假；只影响这位主人。"""
    await env.settings.set_search(A, enabled=False, provider=None, api_key=None)
    assert await _switch(env).is_on(A) is False
    assert await search_route(env.world.storage, A) == "off"
    assert await _switch(env).is_on(B) is True
    await env.settings.set_search(A, enabled=True, provider=None, api_key=None)
    assert await _switch(env).is_on(A) is True


async def test_off_when_key_provider_without_connection(env: Env) -> None:
    """选了搜索密钥：有那条连接 → 真；连接文档没了而设置仍是搜索密钥 → 假（``no_provider``）。"""
    await env.settings.set_search(A, enabled=True, provider=None, api_key="brave-key-1")
    assert await search_route(env.world.storage, A) == "key"
    assert await _switch(env).is_on(A) is True
    await _drop_key_connection(env)
    assert await search_route(env.world.storage, A) == "no_provider"
    assert await _switch(env).is_on(A) is False


async def test_disconnect_key_falls_back_to_model_stays_on(env: Env) -> None:
    """经 ``connections.disconnect`` 断开搜索密钥：开关仍为真。

    与计划原文（「断开之后 → 假」）不同：现有的 ``disconnect`` 断开搜索密钥时把设置回落到
    ``search-model``（``ConnectionSettings._search_back_to_model``），此后 ``RoutedWebSearch`` 照样走
    模型自带的搜索。开关的定义是与 ``RoutedWebSearch`` 不搜的情形逐字一致，所以这里为真；
    「选了搜索密钥却没有连接」只在设置与连接不一致时出现，由上一例直接删文档造出。
    """
    await env.settings.set_search(A, enabled=True, provider=None, api_key="brave-key-1")
    key_id = (await env.settings.search_view(A))["key_connection_id"]
    await env.settings.disconnect(A, key_id)
    assert await search_route(env.world.storage, A) == "model"
    assert await _switch(env).is_on(A) is True


@pytest.mark.parametrize("enabled", [False, True])
def test_provided_only_when_v2(enabled: bool) -> None:
    """第二版开着时组合交出 ``SearchSwitch``（是真开关），关着不交。"""
    cfg = v2_config()
    composer = Composer(cfg.v1, server=cfg, v2=V2Config(enabled=enabled))
    import_event_modules()
    connections.compose(composer)
    ports = composer.ports()
    if enabled:
        assert isinstance(ports[SearchSwitch], ConnectionSearchSwitch)
    else:
        assert SearchSwitch not in ports
