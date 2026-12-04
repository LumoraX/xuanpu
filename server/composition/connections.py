"""组合模块 ``connections``：连接（L5）：主人自己的 Google、飞书与联网搜索。

交出 ``SourceDirectory``（``ConnectionDirectory``）与 ``WebSearch``（``RoutedWebSearch``），第二版开着时
另交 ``SearchSwitch``（``ConnectionSearchSwitch``），第二版对外段开着时再交 ``ChannelSenders``
（``ConnectionChannels``：三种发送能力的守卫发送器）；登记六条
命令、一条查询与 ``ConnectionsExportable``；声明迁移集合 ``connections``。

HTTP 客户端的开关：每家插件一个 ``make_client``（带出口白名单），登记成资源
``connections.http``——应用启动、资源打开时才造三个客户端，并在同一刻造出 12 个插件实例与
过闸包装、两家的 OAuth 对接和搜索密钥那一路，放进组合时就交给各服务的映射里；停机时先把这些
收回（映射清空），再关掉三个客户端。这样组合（含 ``xuanpu migrate`` 只调 ``compose`` 的那一遍）
不造任何客户端，停机后也没有谁还拿着已关掉的客户端：没开跑时取来源抛 ``NotFoundError``、连某一家
抛 ``ProviderNotConfigured``、走搜索密钥抛 ``PortNotReady``，都是明确的错，不静默。
"""

from __future__ import annotations

from contextlib import AsyncExitStack, asynccontextmanager
from dataclasses import dataclass, field
from typing import TYPE_CHECKING, Any, cast

from plugins.connections._common.http import make_client
from plugins.connections.feishu.client import FEISHU_HOSTS, FeishuOAuth
from plugins.connections.feishu.invites import FeishuInvites
from plugins.connections.feishu.send import FeishuMailSender, FeishuMessageSender
from plugins.connections.feishu.sources import (
    FeishuCalendar,
    FeishuContacts,
    FeishuDocs,
    FeishuMail,
    FeishuMessages,
    FeishuSelfMessenger,
    FeishuTasks,
)
from plugins.connections.google.client import GOOGLE_HOSTS, GoogleOAuth
from plugins.connections.google.invites import GoogleInvites
from plugins.connections.google.mail_send import GoogleMailSender
from plugins.connections.google.sources import (
    GoogleCalendar,
    GoogleContacts,
    GoogleDocs,
    GoogleMail,
    GoogleTasks,
)
from plugins.connections.search.sources import BRAVE_HOSTS, KeyWebSearch, ModelWebSearch
from server.composition._clock import clock_of
from server.composition._parts import PortNotReady
from server.contexts.connections import events as _events  # noqa: F401 —— 导入即登记事件类型
from server.contexts.connections.application.apps import AppResolver
from server.contexts.connections.application.directory import ConnectionDirectory
from server.contexts.connections.application.export import ConnectionsExportable
from server.contexts.connections.application.gated import (
    GateCall,
    GatedCalendar,
    GatedContacts,
    GatedDocs,
    GatedMail,
    GatedMessages,
    GatedSelfMessenger,
    GatedTodos,
)
from server.contexts.connections.application.guard import ConnectionGuard
from server.contexts.connections.application.oauth import OAuthFlow
from server.contexts.connections.application.outbound import ConnectionChannels
from server.contexts.connections.application.plugin_settings import PluginSettingsService
from server.contexts.connections.application.search import (
    ConnectionSearchSwitch,
    RoutedWebSearch,
)
from server.contexts.connections.application.settings import ConnectionSettings
from server.contexts.connections.application.tokens import TokenService
from server.contexts.connections.domain.rules import SendPolicy
from server.contexts.connections.forms import command_specs, query_specs
from server.contexts.outbound.application.ports import ChannelSenders
from server.kernel.connectors.sources import SourceDirectory, WebSearch
from server.kernel.connectors.web import SearchSwitch
from server.kernel.gate.ports import Gate, UndoRegistry
from server.kernel.models.ports import ModelGateway, UsageMeter
from server.kernel.secrets import SecretVault
from server.kernel.storage.ports import Storage

if TYPE_CHECKING:
    from collections.abc import AsyncIterator, Callable, Sequence
    from datetime import datetime

    import httpx

    from plugins.connections._common.oauth import OAuthApp, OAuthClient
    from server.composition import Composer
    from server.kernel.config import ServerConfig
    from server.kernel.config_sections.connections import ConnectionsSection
    from server.kernel.connectors.sources import Observation
    from server.kernel.models.ports import UsagePurpose
    from server.kernel.scope import Label, Scope

RESOURCE = "connections.http"

GATED: dict[str, Callable[..., object]] = {
    "calendar": GatedCalendar, "todo": GatedTodos, "contact": GatedContacts,
    "mail": GatedMail, "doc": GatedDocs, "message": GatedMessages,
    "self_message": GatedSelfMessenger,
}
"""来源种类到过闸包装。"""


@dataclass
class _Live:
    """资源打开期间才有的东西；组合时就把这几个映射交给各服务，打开时填、关掉前清空。"""

    oauth: dict[str, OAuthClient] = field(default_factory=dict)
    sources: dict[str, object] = field(default_factory=dict)
    senders: dict[str, object] = field(default_factory=dict)
    """第二版的发送插件（键 ``<provider>.<发送能力>``）；对外段关着时一直是空的。"""
    key_search: KeyWebSearch | None = None

    def clear(self) -> None:
        """收回：之后谁也拿不到已关掉的客户端。"""
        self.oauth.clear()
        self.sources.clear()
        self.senders.clear()
        self.key_search = None


class _KeySearch:
    """搜索密钥那一路：转给资源打开时造的 ``KeyWebSearch``；没打开抛 ``PortNotReady``。"""

    def __init__(self, live: _Live) -> None:
        """记下运行期的那一份。"""
        self._live = live

    async def search(self, scope: Scope, query: str, *, purpose: UsagePurpose,
                     labels: Sequence[Label] | None = None) -> list[Observation]:
        """搜一次；``labels`` 原样转给里面那一家。"""
        inner = self._live.key_search
        if inner is None:
            raise PortNotReady(f"搜索的 HTTP 客户端还没打开：资源 {RESOURCE} 在应用启动时才打开")
        return await inner.search(scope, query, purpose=purpose, labels=labels)


@dataclass(frozen=True)
class _Builder:
    """资源打开时，用三个客户端造出插件实例、过闸包装与 OAuth 对接，填进 ``_Live``。"""

    live: _Live
    tokens: TokenService
    apps: AppResolver
    call: GateCall
    settings: ConnectionSettings
    clock: Callable[[], datetime]
    policy: SendPolicy

    def build(self, google: httpx.AsyncClient, feishu: httpx.AsyncClient,
              search: httpx.AsyncClient) -> None:
        """造全部，按 ``source_id`` 放进来源映射。"""
        grants = self.tokens.grant_source
        now = self.clock

        async def feishu_app() -> OAuthApp:
            """飞书平台应用（发给自己要用应用身份）。"""
            return await self.apps.app("feishu")

        inners: list[Any] = [
            GoogleCalendar(google, grants("google", "calendar"), clock=now),
            GoogleTasks(google, grants("google", "todo"), clock=now),
            GoogleContacts(google, grants("google", "contact"), clock=now),
            GoogleMail(google, grants("google", "mail"), clock=now),
            GoogleDocs(google, grants("google", "doc"), clock=now),
            FeishuCalendar(feishu, grants("feishu", "calendar"), clock=now),
            FeishuTasks(feishu, grants("feishu", "todo"), clock=now),
            FeishuContacts(feishu, grants("feishu", "contact"), clock=now),
            FeishuMail(feishu, grants("feishu", "mail"), clock=now),
            FeishuDocs(feishu, grants("feishu", "doc"), clock=now),
            FeishuMessages(feishu, grants("feishu", "message"), clock=now),
            FeishuSelfMessenger(feishu, grants("feishu", "self_message"), feishu_app,
                                clock=now),
        ]
        for inner in inners:
            provider, kind = inner.source_id.split(".", 1)
            self.live.sources[inner.source_id] = GATED[kind](inner, provider=provider,
                                                             call=self.call)
        if self.policy.active:
            self._build_senders(google, feishu)
        self.live.oauth.update(google=GoogleOAuth(google), feishu=FeishuOAuth(feishu))
        self.live.key_search = KeyWebSearch(search, self.settings.search_api_key, clock=now)


    def _build_senders(self, google: httpx.AsyncClient, feishu: httpx.AsyncClient) -> None:
        """第二版对外段：五个发送插件，按 ``<provider>.<发送能力>`` 放进发送插件映射。"""
        grants, now = self.tokens.grant_source, self.clock
        self.live.senders.update({
            "google.mail_send": GoogleMailSender(google, grants("google", "mail"), clock=now),
            "google.calendar_invite": GoogleInvites(google, grants("google", "calendar"),
                                                    clock=now),
            "feishu.mail_send": FeishuMailSender(feishu, grants("feishu", "mail"), clock=now),
            "feishu.message_send": FeishuMessageSender(feishu, grants("feishu", "message"),
                                                       clock=now),
            "feishu.calendar_invite": FeishuInvites(feishu, grants("feishu", "calendar"),
                                                    clock=now),
        })


def _http_resource(section: ConnectionsSection, transport: httpx.AsyncBaseTransport | None,
                   builder: _Builder) -> Callable[[ServerConfig], Any]:
    """资源 ``connections.http``：打开时造客户端与插件，关掉时先收回再关客户端。"""

    @asynccontextmanager
    async def opened(_: ServerConfig) -> AsyncIterator[None]:
        """三家各一个带出口白名单的客户端；退出时倒序：先清空映射，再逐个关客户端。"""
        timeout = section.http_timeout_seconds
        async with AsyncExitStack() as stack:
            google, feishu, search = [
                await stack.enter_async_context(
                    make_client(hosts, timeout=timeout, transport=transport))
                for hosts in (GOOGLE_HOSTS, FEISHU_HOSTS, BRAVE_HOSTS)]
            stack.callback(builder.live.clear)
            builder.build(google, feishu, search)
            yield

    return opened


def connections_section(composer: Composer) -> ConnectionsSection:
    """本线配置段，回调地址缺省取平台的 ``server.public_url``。

    要完整配置：组合根没拿到它（``composer.server`` 抛 ``RuntimeError``）就照样抛出，不悄悄只认
    本段——回调地址错了，主人连不上还不知道为什么。
    """
    section = cast("ConnectionsSection", composer.config_section("connections"))
    return section.with_public_url(composer.server.public_url)


def compose(composer: Composer, *, transport: httpx.AsyncBaseTransport | None = None) -> None:
    """把连接接进组合根；``transport`` 给测试注入对方平台的假传输（仍包在出口白名单里）。"""
    section = connections_section(composer)
    policy = SendPolicy(active=composer.v2_active("outbound"),
                        google_mail_send=section.google_mail_send)
    storage = composer.require(Storage).get
    vault = composer.require(SecretVault).get
    gate = composer.require(Gate).get
    live = _Live()
    now = clock_of(composer)
    apps = AppResolver(section, vault)
    tokens = TokenService(storage=storage, vault=vault, clients=live.oauth, apps=apps,
                          clock=now, lease_seconds=section.refresh_lease_seconds)
    flow = OAuthFlow(storage=storage, vault=vault, clients=live.oauth, apps=apps, tokens=tokens,
                     clock=now, attempt_ttl_seconds=section.attempt_ttl_seconds, policy=policy)
    settings = ConnectionSettings(storage=storage, vault=vault, tokens=tokens, clock=now,
                                  policy=policy)
    plugin_settings = PluginSettingsService(storage=storage, vault=vault, clock=now)
    guard = ConnectionGuard(storage=storage, tokens=tokens, clock=now)
    call = GateCall(gate=gate, guard=guard)
    builder = _Builder(live=live, tokens=tokens, apps=apps, call=call, settings=settings,
                       clock=now, policy=policy)
    composer.add_resource(RESOURCE, _http_resource(section, transport, builder))
    composer.provide(PluginSettingsService, plugin_settings)
    composer.provide(SourceDirectory, ConnectionDirectory(storage=storage, sources=live.sources))
    composer.provide(WebSearch, RoutedWebSearch(
        storage=storage, model=ModelWebSearch(composer.require(ModelGateway).get, clock=now),
        key=_KeySearch(live), call=call, meter=composer.require(UsageMeter).get))
    if composer.v2_active():
        # 第二版：读网页挂在主人的搜索设置上（契约稿第 8.1 节，开工前评审 R6）
        composer.provide(SearchSwitch, ConnectionSearchSwitch(storage))
    if policy.active:
        # 第二版对外段：守卫过的发送器交给对外目录（N1 稿第 5.1 节），不过闸
        composer.provide(ChannelSenders, ConnectionChannels(
            storage=storage, guard=guard, senders=live.senders, policy=policy))
    for spec in command_specs(flow=lambda: flow, settings=lambda: settings,
                              undo=composer.require(UndoRegistry).get, sending=policy.active):
        composer.register_command(spec)
    for query in query_specs(settings=lambda: settings):
        composer.register_query(query)
    composer.register_exportable(ConnectionsExportable(storage=storage, tokens=tokens, gate=gate,
                                                       settings=settings))
    composer.migration_set("connections")
