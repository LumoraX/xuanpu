"""经组合根接好的管家线：``steward.compose`` 加一整套具名的假实现，给 HTTP 与组合测试用。

``composed()`` 造一个开关开着、测试认证开着的组合根：先调真的 ``server.composition.steward``，
再像 ``tests.fakes.composition_filler`` 那样把还缺的端口补上假实现——只是用 ``make_world()`` 那一套，
测试能拿到具名的假实现（存储、模型、时钟……）。``OwnerInventory`` 用同一个内存存储（生产里由核心
存储资源交出）。假的 agenda 命令经组合根登记（``composer.register_command``），所以管家的命令目录
（``composer.commands``）看得到它们。

``serving()`` 让组合根跑起来（工作者、就绪回调），挂上 ``/v2`` 的 HTTP 客户端。
"""

from __future__ import annotations

from contextlib import asynccontextmanager
from dataclasses import dataclass, replace
from typing import TYPE_CHECKING, Any

import httpx

import server.composition.steward as steward_composition
from server.api import create_app
from server.composition import Composer, import_event_modules
from server.kernel.config import ServerConfig
from server.kernel.models.ports import ModelGateway
from server.kernel.storage.ports import OwnerInventory
from tests.server.steward.harness import make_world, register_agenda_commands
from tests.server.test_v1_wiring import KEY

if TYPE_CHECKING:
    from collections.abc import AsyncIterator

    from server.kernel.commands import CommandSpec, QuerySpec
    from tests.server.steward.harness import World

OWNER_A = {"X-Test-Owner": "own_a"}
OWNER_B = {"X-Test-Owner": "own_b"}


def config(*, enabled: bool = True, **steward: Any) -> ServerConfig:
    """第一版开关、测试认证开着的配置；``steward`` 是 ``v1.steward`` 段。"""
    return ServerConfig.model_validate({
        "data_dir": "/var/lib/xuanpu", "root_key_hash": "a" * 64,
        "master_keys": {"k1": KEY}, "primary_master_key": "k1",
        "v1": {"enabled": enabled, "test_auth": True, "steward": steward}})


@dataclass
class _ComposerBus:
    """把「往总线上登记」转成「往组合根里登记」，给 ``register_agenda_commands`` 用。"""

    composer: Composer

    def register(self, spec: CommandSpec) -> None:
        """登记一条命令。"""
        self.composer.register_command(spec)

    def register_query(self, spec: QuerySpec) -> None:
        """登记一条查询。"""
        self.composer.register_query(spec)


def composed(*, model: ModelGateway | None = None,
             **steward: Any) -> tuple[Composer, World]:
    """组合好的管家线与它用的假实现；``model`` 换掉脚本模型，``steward`` 是配置段。"""
    import_event_modules()
    full = config(**steward)
    w = make_world()
    if model is not None:
        w.ports[ModelGateway] = model
    composer = Composer(full.v1, server=full)
    steward_composition.compose(composer)
    register_agenda_commands(replace(w, bus=_ComposerBus(composer)))  # type: ignore[arg-type]
    taken = set(composer.ports()) | composer.promised_ports()
    for port_type, impl in w.ports.items():
        if port_type not in taken:
            composer.provide(port_type, impl)
    composer.provide(OwnerInventory, w.storage)
    composer.finish()
    return composer, w


@asynccontextmanager
async def serving(platform: Any, composer: Composer) -> AsyncIterator[httpx.AsyncClient]:
    """跑起组合根（工作者、就绪回调），交回挂着 ``/v2`` 的客户端。"""
    app = create_app(platform, composer=composer)
    async with composer.run():
        transport = httpx.ASGITransport(app=app)
        async with httpx.AsyncClient(transport=transport, base_url="http://xuanpu") as http:
            yield http
