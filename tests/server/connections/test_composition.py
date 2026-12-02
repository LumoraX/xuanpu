"""连接线接进组合根：交出的端口、登记的命令与查询、导出、迁移集合，与 HTTP 客户端的开关。"""

from __future__ import annotations

from typing import TYPE_CHECKING, cast

import httpx
import pytest

from server.composition import Composer, PortNotReady, connections, import_event_modules
from server.contexts.connections.application.directory import ConnectionDirectory
from server.contexts.connections.application.gated import (
    GatedCalendar,
    GatedContacts,
    GatedDocs,
    GatedMail,
    GatedMessages,
    GatedSelfMessenger,
    GatedTodos,
)
from server.contexts.connections.application.search import RoutedWebSearch
from server.kernel.connectors.sources import SourceDirectory, WebSearch
from server.kernel.errors import NotFoundError
from server.kernel.secrets import SecretVault
from tests.fakes import composition_filler
from tests.fakes.secrets import MemorySecretVault
from tests.server.connections.conftest import v2_config

if TYPE_CHECKING:
    from server.kernel.config import ServerConfig

COMMANDS = {f"connections.{n}" for n in (
    "connect", "complete", "disconnect", "set_capability", "set_primary", "set_search")}
SOURCES = {
    "google.calendar": GatedCalendar, "google.todo": GatedTodos, "google.contact": GatedContacts,
    "google.mail": GatedMail, "google.doc": GatedDocs,
    "feishu.calendar": GatedCalendar, "feishu.todo": GatedTodos,
    "feishu.contact": GatedContacts, "feishu.mail": GatedMail, "feishu.doc": GatedDocs,
    "feishu.message": GatedMessages, "feishu.self_message": GatedSelfMessenger,
}


class CountingTransport(httpx.AsyncBaseTransport):
    """记下被关了几次的传输；不发任何请求。"""

    def __init__(self) -> None:
        """还没被关过。"""
        self.closed = 0

    async def handle_async_request(self, request: httpx.Request) -> httpx.Response:
        """这里的用例不出网。"""
        raise AssertionError("不该出网")

    async def aclose(self) -> None:
        """记一次关闭。"""
        self.closed += 1


def _composed(cfg: ServerConfig, transport: httpx.AsyncBaseTransport | None = None) -> Composer:
    """本线 + 补齐的假端口，收尾。"""
    composer = Composer(cfg.v1, server=cfg)
    import_event_modules()
    connections.compose(composer, transport=transport)
    composition_filler.compose(composer)
    composer.finish()
    return composer


def test_compose_with_filler_finishes() -> None:
    """本线加补齐模块：收尾成功；来源目录与搜索是本线实现；命令、查询、导出、迁移集合都登记了。"""
    composer = _composed(v2_config())
    assert isinstance(composer.port(SourceDirectory), ConnectionDirectory)
    assert isinstance(composer.port(WebSearch), RoutedWebSearch)
    assert COMMANDS <= set(composer.commands())
    assert "connections.list" in composer.queries()
    assert [e.name for e in composer.exportables()] == ["connections"]
    assert "connections" in composer.migration_sets()


async def test_sources_built_on_start_and_clients_closed_on_stop() -> None:
    """资源打开时才造 12 个过闸来源（每家一个客户端）；停机时三个客户端都关掉，来源随之收回。"""
    counting = CountingTransport()
    composer = _composed(v2_config(), counting)
    directory = cast("ConnectionDirectory", composer.port(SourceDirectory))
    with pytest.raises(NotFoundError):
        directory.get("google.calendar")  # 还没打开：不偷偷建客户端
    composer.provide_platform(SecretVault, MemorySecretVault())
    async with composer.run():
        for source_id, kind in SOURCES.items():
            found = directory.get(source_id)
            assert isinstance(found, kind) and found.source_id == source_id
        with pytest.raises(NotFoundError):
            directory.get("google.message")  # Google 第一版不提供消息
        assert counting.closed == 0
    assert counting.closed == 3  # Google、飞书、搜索各一个客户端
    with pytest.raises(NotFoundError):
        directory.get("google.calendar")


async def test_key_search_not_ready_outside_lifecycle() -> None:
    """没开跑就搜索（选了搜索密钥）：明说客户端还没打开，不静默返回空。"""
    composer = _composed(v2_config())
    search = cast("RoutedWebSearch", composer.port(WebSearch))
    key = search._key  # noqa: SLF001 —— 只看搜索密钥这一路
    with pytest.raises(PortNotReady):
        await key.search(None, "q", purpose=None)  # type: ignore[arg-type]


def _without_redirect(public_url: str | None) -> ServerConfig:
    """本线段不写 ``redirect_base_url``、平台对外地址按给的值的完整配置。"""
    cfg = v2_config()
    section = cfg.v1.connections.model_copy(update={"redirect_base_url": None})
    v1 = cfg.v1.model_copy(update={"connections": section})
    return cfg.model_copy(update={"v1": v1, "public_url": public_url})


def test_redirect_base_defaults_to_public_url() -> None:
    """没写 ``redirect_base_url``：回调地址取平台的 ``public_url``；写了的以本段为准。"""
    composer = Composer(_without_redirect("https://me.example").v1,
                        server=_without_redirect("https://me.example"))
    assert connections.connections_section(composer).redirect_base_url == "https://me.example"
    composer = Composer(v2_config().v1, server=_without_redirect("https://me.example"))
    assert connections.connections_section(composer).redirect_base_url == "https://xp.test"
    composer = Composer(_without_redirect(None).v1, server=_without_redirect(None))
    assert connections.connections_section(composer).redirect_base_url is None
