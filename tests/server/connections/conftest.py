"""连接线测试的公共夹具：内存存储、内存保管库、可推进的时钟与假的 OAuth 对接；
以及整条线接进组合根、经 HTTP 跑的一套（``rig``）。

工作区用 importlib 导入模式，测试模块之间不能互相 import，共用的东西都经夹具提供。
"""

from __future__ import annotations

import base64
from dataclasses import dataclass, field
from datetime import UTC, datetime, timedelta
from typing import TYPE_CHECKING, Any, cast
from urllib.parse import parse_qs, urlencode, urlsplit

import anyio
import httpx
import pytest

from plugins.connections._common.oauth import Identity, OAuthApp, TokenSet
from plugins.connections.feishu.client import FEISHU_HOSTS
from plugins.connections.google.client import GOOGLE_HOSTS
from plugins.connections.search.sources import BRAVE_HOSTS
from server.api import create_app
from server.composition import Composer, connections, gate, import_event_modules
from server.contexts.connections.application.apps import AppResolver
from server.contexts.connections.application.oauth import OAuthFlow
from server.contexts.connections.application.settings import ConnectionSettings
from server.contexts.connections.application.tokens import TokenService
from server.contexts.connections.forms import command_specs, query_specs
from server.kernel.commands import InMemoryCommandBus
from server.kernel.config import ServerConfig
from server.kernel.config_sections.connections import ConnectionsSection, OAuthAppSection
from server.kernel.connectors.sources import SourceDirectory
from server.kernel.secrets import SecretVault
from server.kernel.storage.controlplane import InMemoryControlPlane
from server.kernel.storage.memory import MemoryStorage
from server.kernel.storage.ports import Storage
from tests.fakes import composition_filler
from tests.fakes.gate import FakeUndo, TableGate
from tests.fakes.models import FakeBudget
from tests.fakes.secrets import MemorySecretVault
from tests.plugins.connections.fake_brave import FakeBrave
from tests.plugins.connections.fake_feishu import FakeFeishu
from tests.plugins.connections.fake_google import FakeGoogle

if TYPE_CHECKING:
    from collections.abc import AsyncIterator, Iterable, Sequence

    from server.contexts.connections.application.oauth import Completed
    from server.contexts.connections.domain.models import CapabilityKind, OAuthProvider
    from server.kernel.scope import Scope

T0 = datetime(2026, 11, 30, 8, 0, tzinfo=UTC)
GOOGLE_SECRET = "google-app-secret-value"
FEISHU_SECRET = "feishu-app-secret-value"


class StepClock:
    """可推进的时钟：调用返回当前时间，``advance`` 往前推。"""

    def __init__(self, now: datetime) -> None:
        """起始时间必须带时区。"""
        self.now = now

    def __call__(self) -> datetime:
        """当前时间。"""
        return self.now

    def advance(self, seconds: float) -> None:
        """往前推若干秒。"""
        self.now += timedelta(seconds=seconds)


@dataclass
class FakeOAuthClient:
    """内存里的假 ``OAuthClient``：记下换令牌、刷新、撤销的次数，可设刷新出错与刷新耗时。"""

    provider: str
    exchanged: int = 0
    refreshed: int = 0
    revoked: list[str] = field(default_factory=list)
    refresh_error: Exception | None = None
    refresh_delay: float = 0.0
    rotate_refresh: bool = False
    revoke_supported: bool = True
    expires_in: int | None = 3600
    account: str = "me@x.com"
    last_scopes: tuple[str, ...] = ()
    last_verifier: str | None = None
    apps_seen: list[OAuthApp] = field(default_factory=list)
    _serial: int = 0

    def _next(self) -> int:
        """令牌序号。"""
        self._serial += 1
        return self._serial

    def scopes_for(self, kinds: Iterable[str]) -> tuple[str, ...]:
        """每类一个范围：``<provider>:<kind>``。"""
        return tuple(f"{self.provider}:{k}" for k in sorted(kinds))

    def authorize_url(self, app: OAuthApp, *, scopes: Sequence[str], state: str,
                      code_challenge: str) -> str:
        """拼授权地址，并记下这次申请的范围（换令牌时原样给回）。"""
        self.apps_seen.append(app)
        self.last_scopes = tuple(scopes)
        query = urlencode({"client_id": app.client_id, "redirect_uri": app.redirect_uri,
                           "scope": " ".join(scopes), "state": state,
                           "code_challenge": code_challenge, "code_challenge_method": "S256"})
        return f"https://auth.{self.provider}.test/authorize?{query}"

    async def exchange_code(self, app: OAuthApp, *, code: str, code_verifier: str) -> TokenSet:
        """换令牌：每次给一对新令牌。"""
        self.exchanged += 1
        self.last_verifier = code_verifier
        n = self._next()
        return TokenSet(f"{self.provider}-access-{n}", f"{self.provider}-refresh-{n}",
                        self.expires_in, self.last_scopes)

    async def refresh(self, app: OAuthApp, refresh_token: str) -> TokenSet:
        """刷新：先记次数，再等 ``refresh_delay`` 秒（让并发真的撞上），再按设置出错或给新令牌。"""
        self.refreshed += 1
        await anyio.sleep(self.refresh_delay)
        if self.refresh_error is not None:
            raise self.refresh_error
        n = self._next()
        new_refresh = f"{self.provider}-refresh-{n}" if self.rotate_refresh else None
        return TokenSet(f"{self.provider}-access-{n}", new_refresh, self.expires_in, ())

    async def revoke(self, app: OAuthApp, token: str) -> bool:
        """撤销：记下撤的是哪一个；不支持时返回 False。"""
        if not self.revoke_supported:
            return False
        self.revoked.append(token)
        return True

    async def identity(self, access_token: str) -> Identity:
        """令牌对应的账号。"""
        return Identity(account=self.account, owner_ids=(self.account,))


def state_of(url: str) -> str:
    """从授权地址里取 ``state``。"""
    return parse_qs(urlsplit(url).query)["state"][0]


@dataclass
class World:
    """一套接好的连接应用层：存储、保管库、时钟、两家假对接、令牌服务与授权流程。"""

    clock: StepClock
    storage: MemoryStorage
    vault: MemorySecretVault
    google: FakeOAuthClient
    feishu: FakeOAuthClient
    section: ConnectionsSection
    apps: AppResolver
    tokens: TokenService
    flow: OAuthFlow

    async def events(self, scope: Scope, type_: str) -> list[dict[str, Any]]:
        """读这位主人某一类事件的载荷。"""
        return [e.payload for e in await self.storage.read(scope, types={type_})]

    async def connect(self, scope: Scope, provider: OAuthProvider,
                      kinds: frozenset[CapabilityKind] | None = None) -> Completed:
        """走一遍 start 与 complete（不绑浏览器）。"""
        url = await self.flow.start(scope, provider, kinds, browser_hash=None)
        return await self.flow.complete(scope, provider, code="the-code", state=state_of(url),
                                        browser_hash=None)


def make_section(**overrides: Any) -> ConnectionsSection:
    """配好 Google、飞书与回调地址的配置段。"""
    values: dict[str, Any] = {
        "redirect_base_url": "https://xp.test/",
        "google": OAuthAppSection(client_id="g-client", client_secret_ref="google-app"),
        "feishu": OAuthAppSection(client_id="f-client", client_secret_ref="feishu-app"),
    }
    values.update(overrides)
    return ConnectionsSection(**values)


@pytest.fixture
def section() -> ConnectionsSection:
    """配好 Google、飞书与 ``redirect_base_url`` 的配置段。"""
    return make_section()


@pytest.fixture
def section_factory() -> Any:
    """造配置段的工厂（可覆盖字段）。"""
    return make_section


@pytest.fixture
async def world(section: ConnectionsSection) -> World:
    """接好的一套；应用 secret 预先放进 ``platform`` 租户。"""
    clock = StepClock(T0)
    storage = MemoryStorage(clock=clock)
    vault = MemorySecretVault()
    await vault.put("platform", "google-app", GOOGLE_SECRET, actor="test")
    await vault.put("platform", "feishu-app", FEISHU_SECRET, actor="test")
    google, feishu = FakeOAuthClient("google"), FakeOAuthClient("feishu")
    clients = {"google": google, "feishu": feishu}
    apps = AppResolver(section, lambda: vault)
    tokens = TokenService(storage=lambda: storage, vault=lambda: vault, clients=clients,
                          apps=apps, clock=clock, lease_seconds=section.refresh_lease_seconds)
    flow = OAuthFlow(storage=lambda: storage, vault=lambda: vault, clients=clients, apps=apps,
                     tokens=tokens, clock=clock, attempt_ttl_seconds=section.attempt_ttl_seconds)
    return World(clock, storage, vault, google, feishu, section, apps, tokens, flow)


@pytest.fixture
def state_from() -> Any:
    """从授权地址取 ``state`` 的函数。"""
    return state_of


@dataclass
class Env:
    """在 ``World`` 上再接好设置服务、命令总线、闸门与撤回登记处。"""

    world: World
    settings: ConnectionSettings
    gate: TableGate
    bus: InMemoryCommandBus
    undo: FakeUndo


@pytest.fixture
async def env(world: World) -> Env:
    """六条命令与一条查询都登记在 ``InMemoryCommandBus(TableGate(FakeBudget()))`` 上。"""
    settings = ConnectionSettings(storage=lambda: world.storage, vault=lambda: world.vault,
                                  tokens=world.tokens, clock=world.clock)
    gate = TableGate(FakeBudget())
    bus = InMemoryCommandBus(gate)
    undo = FakeUndo(world.clock, bus)  # type: ignore[arg-type]
    for spec in command_specs(flow=lambda: world.flow, settings=lambda: settings,
                              undo=lambda: undo):
        bus.register(spec)
    for query in query_specs(settings=lambda: settings):
        bus.register_query(query)
    return Env(world, settings, gate, bus, undo)


# ---- 整条线接进组合根、经 HTTP 走的一套（Task 9 的接线、接口与端到端验收用）----

APP_SECRETS = {"google-app": GOOGLE_SECRET, "feishu-app": "app-secret"}
"""平台应用 secret：飞书的要与 ``FakeFeishu.app`` 对上，应用令牌才发得出来。"""
NONCE_COOKIE = "xp_conn_nonce"


def v2_config(*, enabled: bool = True) -> ServerConfig:
    """第一版开关可调、测试认证开着、配好 Google 与飞书应用的完整配置。

    开关关着的配置要求给 ``models``，所以先按开着校验，再把开关拨到关。
    """
    key = base64.b64encode(b"k" * 32).decode()
    cfg = ServerConfig.model_validate({
        "data_dir": "/var/lib/xuanpu", "root_key_hash": "a" * 64, "master_keys": {"k1": key},
        "primary_master_key": "k1",
        "v1": {"enabled": True, "test_auth": True, "connections": {
            "redirect_base_url": "https://xp.test",
            "google": {"client_id": "g-client", "client_secret_ref": "google-app"},
            "feishu": {"client_id": "app-id", "client_secret_ref": "feishu-app"}}}})
    if enabled:
        return cfg
    return cfg.model_copy(update={"v1": cfg.v1.model_copy(update={"enabled": False})})


def routed(google: FakeGoogle, feishu: FakeFeishu, brave: FakeBrave) -> httpx.MockTransport:
    """按主机把请求分给三家假服务；别的主机回 599（白名单本来就放不过去）。"""

    def handle(request: httpx.Request) -> httpx.Response:
        """按主机分发。"""
        host = request.url.host
        if host in GOOGLE_HOSTS:
            return google.handler(request)
        if host in FEISHU_HOSTS:
            return feishu.handler(request)
        if host in BRAVE_HOSTS:
            return brave.handler(request)
        return httpx.Response(599)

    return httpx.MockTransport(handle)


def compose_v2(transport: httpx.AsyncBaseTransport | None, *, enabled: bool = True) -> Composer:
    """真闸门 + 本线 + 补齐的假端口，收尾。"""
    cfg = v2_config(enabled=enabled)
    composer = Composer(cfg.v1, server=cfg)
    if enabled:
        import_event_modules()
        gate.compose(composer)
        connections.compose(composer, transport=transport)
        composition_filler.compose(composer)
    composer.finish()
    return composer


@dataclass
class Rig:
    """跑起来的应用：HTTP 客户端、组合根、三家假服务、保管库与请求过的路径。"""

    http: httpx.AsyncClient
    composer: Composer
    google: FakeGoogle
    feishu: FakeFeishu
    brave: FakeBrave
    vault: MemorySecretVault
    paths: list[str]

    @property
    def storage(self) -> MemoryStorage:
        """组合根里的内存存储（补齐模块给的）。"""
        return cast("MemoryStorage", self.composer.port(Storage))

    @property
    def directory(self) -> SourceDirectory:
        """本线交出的来源目录。"""
        return cast("SourceDirectory", self.composer.port(SourceDirectory))

    async def connect(self, provider: str, owner: str = "own_a",
                      capabilities: list[str] | None = None) -> str:
        """经 HTTP 走一遍 start 与带 Cookie 的回调，返回连接 id。"""
        headers = {"X-Test-Owner": owner}
        body = None if capabilities is None else {"capabilities": capabilities}
        started = await self.http.post(f"/v2/connections/{provider}/start", headers=headers,
                                       json=body)
        assert started.status_code == 200 and started.json()["ok"], started.text
        state = state_of(started.json()["data"]["authorize_url"])
        back = await self.http.get(f"/v2/connections/{provider}/callback", headers=headers,
                                   params={"code": f"code-{provider}-{owner}-zq8", "state": state})
        assert back.status_code == 303, back.text
        query = parse_qs(urlsplit(back.headers["location"]).query)
        assert query["status"] == ["connected"], query
        return query["connection"][0]


@pytest.fixture
async def rig(world_opener: Any, local_sandboxes: Any) -> AsyncIterator[Rig]:
    """平台 + 组合根跑起来（资源打开、接线补齐），经 ASGI 发 https 请求；应用 secret 预置好。"""
    opened = await world_opener(store=InMemoryControlPlane(), sandboxes=local_sandboxes())
    try:
        google, feishu, brave = FakeGoogle(), FakeFeishu(), FakeBrave()
        composer = compose_v2(routed(google, feishu, brave))
        vault = MemorySecretVault()
        for name, value in APP_SECRETS.items():
            await vault.put("platform", name, value, actor="test")
        composer.provide_platform(SecretVault, vault)
        app = create_app(opened.platform, composer=composer)
        paths: list[str] = []

        async def remember(request: httpx.Request) -> None:
            """记下请求的路径。"""
            paths.append(request.url.path)

        async with composer.run(), httpx.AsyncClient(
                transport=httpx.ASGITransport(app=app), base_url="https://xuanpu",
                event_hooks={"request": [remember]}) as http:
            yield Rig(http, composer, google, feishu, brave, vault, paths)
    finally:
        await opened.platform.close()
