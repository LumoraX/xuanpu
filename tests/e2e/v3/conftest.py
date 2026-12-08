"""第 4 波（第三版）端到端测试夹具：零假端口全真组合（``lane_modules()``）、真实 HTTP 与事件流。

与 ``tests/e2e/v1`` 同原则：所有 12 个第三版端口全部由真实生产组合模块提供（不挂载
``tests.fakes.composition_filler``），只在基础设施边界注入可控时钟、内存存储与临时数据目录，
以便在单个测试进程内快速、确定性地串联 O1–O3、M1–M2、E1–E2 与 HTTP `/v2/*` 完整闭环。
"""

from __future__ import annotations

import asyncio
import base64
from contextlib import asynccontextmanager
from datetime import UTC, datetime, timedelta
from typing import TYPE_CHECKING, Any

import httpx
from fastapi import FastAPI

from server.api.app import _install_error_handlers
from server.api.v2 import mount
from server.composition import Composer, compose_all, lane_modules
from server.contexts.evolution.api import EvolutionApi
from server.contexts.governance.compartments_api import CompartmentsApi
from server.contexts.organization.api import OrganizationApi
from server.kernel.clock import WallClock
from server.kernel.config import ServerConfig
from server.kernel.config_sections.v2 import V2_SEGMENTS
from server.kernel.config_sections.v3 import V3_SEGMENTS
from server.kernel.events.ports import EventReader
from server.kernel.federation.ports import (
    FederationIdentity,
    FederationInbox,
    FederationOutbox,
    MembershipRegistry,
)
from server.kernel.owner.directory import OwnerDirectory
from server.kernel.owner.directory_memory import MemoryOwnerDirectory
from server.kernel.owner.domain import Owner
from server.kernel.owner.identity.memory import InMemoryIdentityStore
from server.kernel.owner.identity.store import IdentityStore
from server.kernel.owner.ports import OwnerProfile
from server.kernel.owner.profiles import Preferences, ProfileStore
from server.kernel.plugins.ports import (
    BrowserSandboxPort,
    MarketCatalogPort,
    OwnerPluginHost,
    SandboxTestRunner,
)
from server.kernel.scope import CompartmentAccess, OrgAdminVerifier, OwnerId, Scope, ScopeIssuer
from server.kernel.secrets import SecretVault
from server.kernel.storage.controlplane import ControlPlaneStore, InMemoryControlPlane
from server.kernel.storage.memory import MemoryStorage
from server.kernel.storage.ports import OwnerInventory, Storage
from tests.fakes.secrets import MemorySecretVault

if TYPE_CHECKING:
    from collections.abc import AsyncIterator, Callable
    from pathlib import Path

T0 = datetime(2026, 12, 8, 9, 0, tzinfo=UTC)
"""端到端场景起始墙钟时间。"""

MASTER_KEY = base64.b64encode(b"k" * 32).decode()
"""测试主密钥（32 字节）。"""

REAL_V3_PORTS: tuple[type[object], ...] = (
    OrgAdminVerifier,
    CompartmentAccess,
    FederationIdentity,
    FederationOutbox,
    FederationInbox,
    MembershipRegistry,
    OrganizationApi,
    CompartmentsApi,
    MarketCatalogPort,
    OwnerPluginHost,
    SandboxTestRunner,
    BrowserSandboxPort,
    EvolutionApi,
)
"""第三版全部 13 个真实端口（含进程外浏览器）。"""


class AdjustableClock:
    """可前进的墙钟（满足 ``WallClock`` 的无参可调用协议）。"""

    def __init__(self, initial: datetime = T0) -> None:
        """从 ``initial`` 开始计时。"""
        self._now = initial

    def __call__(self) -> datetime:
        """返回当前 UTC 时间。"""
        return self._now

    def now(self) -> datetime:
        """兼容方法式读取当前 UTC 时间。"""
        return self._now

    def advance(self, **kwargs: float) -> datetime:
        """向前拨快指定时长。"""
        self._now = self._now + timedelta(**kwargs)
        return self._now


class V3World:
    """运行中的全真第三版单节点环境：真实组合根、真实事件分发与真实 ``/v2/*`` HTTP 客户端。"""

    def __init__(
        self,
        *,
        data_dir: Path,
        composer: Composer,
        storage: MemoryStorage,
        directory: MemoryOwnerDirectory,
        clock: AdjustableClock,
        app: FastAPI,
        client: httpx.AsyncClient,
    ) -> None:
        """保存已打开的运行资源。"""
        self.data_dir = data_dir
        self.composer = composer
        self.storage = storage
        self.directory = directory
        self.clock = clock
        self.app = app
        self.client = client

    def port[T](self, port_type: type[T]) -> T:
        """从组合根取真实端口。"""
        return self.composer.port(port_type)

    async def register_person(
        self,
        owner_id: str,
        *,
        display_name: str,
        email: str,
        locale: str = "zh-CN",
        timezone: str = "Asia/Shanghai",
    ) -> tuple[OwnerId, Scope, dict[str, str]]:
        """在目录与资料库登记一名个人主人，返回 ``(owner_id, owner_scope, http_headers)``。"""
        oid = OwnerId(owner_id)
        if await self.directory.get_owner(oid) is None:
            await self.directory.create_owner(
                Owner(oid, "active", self.clock.now(), kind="person"), None,
            )
        issuer: ScopeIssuer = self.port(ScopeIssuer)
        scope = await issuer.owner(oid)
        async with self.storage.unit_of_work(scope) as uow:
            await ProfileStore(self.storage).create(
                uow,
                scope,
                OwnerProfile(oid, display_name, email, locale, timezone, kind="person"),
                Preferences(),
            )
        return oid, scope, {"X-Test-Owner": owner_id}

    async def wait_for(self, predicate: Callable[[], Any], *, timeout: float = 5.0) -> None:
        """轮询异步或同步断言直到成立（用于等待真实后台事件分发完成）。"""
        deadline = asyncio.get_running_loop().time() + timeout
        while True:
            result = predicate()
            if asyncio.iscoroutine(result):
                result = await result
            if result:
                return
            if asyncio.get_running_loop().time() >= deadline:
                raise AssertionError("等待第三版后台事件处理超时")
            await asyncio.sleep(0.02)


@asynccontextmanager
async def open_v3_world(
    tmp_path: Path,
    *,
    market_extra: dict[str, Any] | None = None,
    overrides: dict[type[Any], object] | None = None,
    extra_commands: tuple[Any, ...] = (),
) -> AsyncIterator[V3World]:
    """用全部真实 ``lane_modules()``（零假端口补齐）启动一个完整第三版应用。"""
    data_dir = tmp_path / "xuanpu_data"
    data_dir.mkdir(parents=True, exist_ok=True)
    v2_sections = {name: {"enabled": True} for name in V2_SEGMENTS}
    v3_sections: dict[str, Any] = {name: {"enabled": True} for name in V3_SEGMENTS}
    if market_extra:
        v3_sections["market"] = {"enabled": True, **market_extra}

    config = ServerConfig.model_validate({
        "data_dir": str(data_dir),
        "root_key_hash": "a" * 64,
        "master_keys": {"k1": MASTER_KEY},
        "primary_master_key": "k1",
        "public_url": "http://test",
        "v1": {"enabled": True, "test_auth": True},
        "v2": {"enabled": True, **v2_sections},
        "v3": {"enabled": True, **v3_sections},
    })

    clock = AdjustableClock(T0)
    storage = MemoryStorage(clock=clock)
    directory = MemoryOwnerDirectory()
    control = InMemoryControlPlane()
    base_overrides: dict[type[Any], object] = {
        Storage: storage,
        EventReader: storage,
        OwnerInventory: storage,
        ControlPlaneStore: control,
        IdentityStore: InMemoryIdentityStore(control),
        OwnerDirectory: directory,
        SecretVault: MemorySecretVault(),
        WallClock: clock,
    }
    if overrides:
        base_overrides.update(overrides)

    from server.kernel.commands import CommandBus
    composer = compose_all(config, modules=lane_modules(), overrides=base_overrides)
    if extra_commands:
        bus = composer.port(CommandBus)
        for spec in extra_commands:
            composer.register_command(spec)
            bus.register(spec)
    for port_type in REAL_V3_PORTS:
        impl = composer.port(port_type)
        assert not type(impl).__name__.startswith("Fake"), (
            f"端口 {port_type.__name__} 落入了假实现 {type(impl).__name__}"
        )

    app = FastAPI()
    _install_error_handlers(app)
    mount(app, composer)

    transport = httpx.ASGITransport(app=app, client=("127.0.0.1", 12345))
    async with composer.run(), httpx.AsyncClient(transport=transport, base_url="http://test") as client:
        yield V3World(
            data_dir=data_dir,
            composer=composer,
            storage=storage,
            directory=directory,
            clock=clock,
            app=app,
            client=client,
        )
