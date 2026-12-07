"""组合根：第一版各线把自己的实现接到端口上（规范第 10 节）。

每条有后端的线在 ``server/composition/<线>.py`` 里写一个同步的 ``compose(composer)``：用 ``provide``
交出自己实现的端口，要异步打开的（连接池、库文件）用 ``add_resource`` 登记、打开后作为端口交出；
用 ``require`` 声明要用的端口（交回 ``Lazy``，在处理函数、``on_ready``、工作者里 ``get()``，所以
不必在意文件名顺序）；用 ``register_command`` 等登记命令、查询、事件处理器与工作者。
``compose_all`` 按文件名顺序调用它们，最后一次性检查：被 ``require`` 的端口都有实现（同步交出的或
资源会交出的），缺了就抛 ``MissingPort`` 并说出缺的每一个——启动失败，不带着窟窿跑。
``compose_all`` 自己是同步的，从不 await。

收尾时接上：

- 命令总线：已有人交出 ``CommandBus`` 就用它，否则要 ``Gate`` 并用它造一条 ``InMemoryCommandBus``；
  把登记的命令与查询交给总线，并把总线作为 ``CommandBus`` 端口交出。
- 事件处理器：有人 ``on_event`` 时要 ``EventHandlerRegistry``，把处理器交给它。
- 第一版开着时 ``/v2`` 要用的端口：``ScopeIssuer``（认主人）与 ``Storage``（存上传的文件）。

这些接线要的端口若由资源提供，就推迟到资源打开之后。应用的生命周期里 ``run()`` 依次：核对平台端口
都交了 → 按登记顺序打开资源 → 补上推迟的接线 → 调 ``on_ready`` → 启动工作者；停机时倒序收回。

平台端口（``PLATFORM_PORTS``：密钥库、控制面、身份、凭据、对象存储）由应用的生命周期在 ``run()``
之前用 ``provide_platform`` 交出，``finish`` 把它们算作会有的。各线的迁移集合用 ``migration_set``
声明，``xuanpu migrate`` 与核心存储打开时一起执行（见 ``declared_migration_sets``）。

``compose_all`` 先导入 ``server/contexts`` 与 ``server/kernel`` 下全部的 ``events.py``：事件类型在
那里用 ``@event_type`` 登记，不靠别的模块碰巧先导入。

开关（``v1.enabled``）关着时 ``compose_all`` 不调任何线的模块，什么都不接；``run()`` 什么都不打开、
不启动，``/v2`` 下一律 404。测试用 ``modules=`` 指定要调的模块（如 ``tests.fakes.composition`` 把全部
端口接上假实现）；``server`` 下的代码不 import ``tests``，所以假实现的接线不放在本包里。

第二版（W3-0 契约稿第 12.2 节）：``Composer.v2`` 是第二版配置，``v2_active(段)`` 判断生效、
``v2_section(段)`` 取配置段；``extend(种类, 扩展)`` / ``extensions(种类)`` 是扩展登记表，各线往里
登记、用的一方按登记先后现取，收尾之后不再收。第二版开着时 ``Composer`` 造一把「主人说的」盖戳钥匙
（``seal_key()``），只交给 ``_wire`` 造的命令总线与 ``server/composition/gate.py`` 造的真闸门，不进端口表；
``_wire`` 造的总线是第二版的（带暂存 ``DeferredStore``、时钟、``OwnerWords`` 与这把钥匙）。

第三版（W4-0 契约稿第 10.1 节）：``Composer.v3`` 是第三版配置，``v3_active(段)`` 判断生效（要第一、二、
三版都开着）、``v3_section(段)`` 取配置段；关着时组合根的行为与第二版逐字相同。

``compose_all(..., overrides={端口类型: 实现})`` 让测试与评测在任何模块组合之前先交出某些端口，之后
模块对这些端口的 ``provide`` / ``provide_platform`` / ``add_resource(provides=...)`` 一律跳过（打一条
DEBUG 日志），覆盖的实现始终胜出——真实现并进来之后也能强制用确定的假实现（如 ``ScriptedModel``）。
"""

from __future__ import annotations

import importlib
import inspect
import logging
import pkgutil
from collections.abc import Awaitable, Callable  # noqa: TC003 —— dataclass 字段标注
from contextlib import AsyncExitStack, asynccontextmanager
from dataclasses import dataclass
from pathlib import Path
from typing import TYPE_CHECKING, Any, cast

import anyio

from server.composition._parts import Lazy, MissingPort, PortNotReady, Resource, _Resolver
from server.composition._platform import PLATFORM_PORTS, platform_port_impls
from server.kernel.clock import WallClock
from server.kernel.commands import CommandBus, CommandSpec, InMemoryCommandBus, QuerySpec
from server.kernel.commands_deferred import DeferredStore
from server.kernel.config_sections.v2 import V2Config, v2_active
from server.kernel.config_sections.v3 import V3Config, v3_active
from server.kernel.events.ports import EventHandlerRegistry
from server.kernel.gate.ports import Gate, OwnerWords
from server.kernel.gate.seal import SealKey
from server.kernel.scope import ScopeIssuer
from server.kernel.storage.migrations.runner import all_sets
from server.kernel.storage.ports import Storage

if TYPE_CHECKING:
    from collections.abc import AsyncIterator, Coroutine, Mapping, Sequence
    from contextlib import AbstractAsyncContextManager

    from server.kernel.config import ServerConfig
    from server.kernel.config_sections import LaneSection, V1Config
    from server.kernel.events.envelope import EventEnvelope
    from server.kernel.export import Exportable, LegacyImportable

__all__ = [
    "CORE_MIGRATION_SET",
    "PLATFORM_PORTS",
    "Composer",
    "EventBinding",
    "Lazy",
    "MissingPort",
    "PortNotReady",
    "compose_all",
    "declared_migration_sets",
    "import_event_modules",
    "lane_modules",
    "platform_port_impls",
]

logger = logging.getLogger(__name__)

CORE_MIGRATION_SET = "core"
"""核心存储（文档、事件、索引、对象）的迁移集合，总是第一个执行。"""


@dataclass(frozen=True)
class EventBinding:
    """一条事件处理器登记：事件类型、处理函数、处理器名字。"""

    type: str
    handler: Callable[[EventEnvelope], Awaitable[None]]
    name: str


ReadyCallback = Callable[["Composer"], Awaitable[None] | None]
"""``on_ready`` 的回调：资源都打开之后、工作者启动之前调一次。"""


class Composer(_Resolver):
    """组合根：收集各线交出的端口实现、资源、声明的需要、命令、查询、事件处理器与工作者。

    端口以类型为键（通常是 ``Protocol``）；同一端口只能交出一次（``provide`` 或资源的
    ``provides``）。``config_section`` 取 ``v1`` 里这条线的配置段。
    """

    def __init__(self, v1: V1Config, *, server: ServerConfig | None = None,
                 overrides: Mapping[type[Any], object] | None = None,
                 v2: V2Config | None = None, v3: V3Config | None = None) -> None:
        """注入第一版配置；``server`` 是完整配置（线要用数据目录等时取），测试可不给。

        ``overrides`` 是先交出的端口：之后模块再交同一端口时跳过，覆盖的实现胜出（测试与评测用）。
        ``v2`` 是第二版的配置；不给取 ``server.v2``，再没有就是缺省的 ``V2Config()``（关着）。
        ``v3`` 是第三版的配置；不给取 ``server.v3``，再没有就是缺省的 ``V3Config()``（关着）。
        """
        self.v1 = v1
        self.v2 = v2 if v2 is not None else (server.v2 if server is not None else V2Config())
        self.v3 = v3 if v3 is not None else (server.v3 if server is not None else V3Config())
        self._server = server
        self._extensions: dict[type[Any], list[Any]] = {}
        self._ports: dict[type[Any], object] = dict(overrides or {})
        self._overridden: frozenset[type[Any]] = frozenset(overrides or ())
        self._required: dict[type[Any], None] = {}
        self._commands: dict[str, CommandSpec] = {}
        self._queries: dict[str, QuerySpec] = {}
        self._exportables: list[Exportable] = []
        self._legacy: list[LegacyImportable] = []
        self._events: list[EventBinding] = []
        self._workers: dict[str, Callable[[], Coroutine[Any, Any, None]]] = {}
        self._resources: list[Resource] = []
        self._ready: list[ReadyCallback] = []
        self._finish_callbacks: list[Callable[[Composer], None]] = []
        self._migration_sets: list[str] = []
        self._finished = False
        self._wired = False
        self._running = False
        # 「主人说的」的盖戳钥匙：只给命令总线与真闸门，不进端口表（开工前评审 R3）
        self._seal_key: SealKey | None = SealKey() if self.v2_active() else None

    @property
    def enabled(self) -> bool:
        """第一版开着没有。"""
        return self.v1.enabled

    @property
    def server(self) -> ServerConfig:
        """完整配置；构造时没给抛 ``RuntimeError``。"""
        if self._server is None:
            raise RuntimeError("这个组合根没有拿到完整配置（只在测试里会这样）")
        return self._server

    # ---- 端口 ----

    def provide(self, port_type: type[Any], impl: object) -> None:
        """交出一个端口的实现；同一端口交两次（含资源会交出的）抛 ``ValueError``。"""
        if self._skip_overridden(port_type):
            return
        self._check_unclaimed(port_type)
        self._ports[port_type] = impl

    def require[T](self, port_type: type[T]) -> Lazy[T]:
        """声明要用一个端口，交回延迟取的 ``Lazy``；``compose_all`` 收尾时检查有没有人交出实现。"""
        self._required[port_type] = None
        return Lazy(self, port_type)

    def add_resource(self, name: str,
                     factory: Callable[[ServerConfig], AbstractAsyncContextManager[Any]], *,
                     provides: type[Any] | tuple[type[Any], ...] | None = None) -> None:
        """登记一项异步资源：应用启动时按登记顺序打开、停机时倒序关掉。

        ``provides`` 是一个端口类型或一组端口类型：打开时交出的值同时作为它们每一个的实现。
        重名、或其中任一端口已有实现抛 ``ValueError``。驱动（asyncpg、aiosqlite 等）在 ``factory``
        里导入，``compose`` 里不连任何东西。
        """
        if any(r.name == name for r in self._resources):
            raise ValueError(f"资源 {name} 已经登记过")
        ports = () if provides is None else provides if isinstance(provides, tuple) else (provides,)
        if len(set(ports)) != len(ports):
            raise ValueError(f"资源 {name} 的 provides 里有重复的端口")
        # 被覆盖的端口不归这项资源交出：资源照常打开，只是不顶掉覆盖的实现
        ports = tuple(t for t in ports if not self._skip_overridden(t))
        for port_type in ports:
            self._check_unclaimed(port_type)
        self._resources.append(Resource(name, factory, ports))

    def provide_platform(self, port_type: type[Any], impl: object) -> None:
        """交出一个平台端口的实现（应用的生命周期在 ``run()`` 之前调用；收尾前后都可以）。

        只收 ``PLATFORM_PORTS`` 里的端口，别的抛 ``ValueError``；已有实现（组合模块已交出，测试里
        的假实现就是这样）同样抛 ``ValueError``——平台不悄悄盖掉别人的实现。
        """
        if port_type not in PLATFORM_PORTS:
            raise ValueError(f"{port_type.__name__} 不是平台端口；平台端口只有 "
                             f"{'、'.join(t.__name__ for t in PLATFORM_PORTS)}")
        if self._skip_overridden(port_type):
            return
        self._check_unclaimed(port_type)
        self._ports[port_type] = impl

    def _skip_overridden(self, port_type: type[Any]) -> bool:
        """端口已被 ``overrides`` 交出：记一条 DEBUG 并告诉调用者跳过。"""
        if port_type not in self._overridden:
            return False
        logger.debug("端口 %s 已被 overrides 覆盖，跳过模块的提供", port_type.__name__)
        return True

    def promised_ports(self) -> frozenset[type[Any]]:
        """还没交出、但会有的端口：资源打开时交出的，与还没交的平台端口。"""
        from_resources = {t for r in self._resources for t in r.provides}
        return frozenset((from_resources | set(PLATFORM_PORTS)) - set(self._ports))

    def migration_set(self, name: str) -> None:
        """声明这条线要用的迁移集合（``server/kernel/storage/migrations/<name>/``）。

        ``xuanpu migrate`` 与核心存储打开时按声明顺序执行（``core`` 总在最前）；声明两次只算一次。
        没有这个集合抛 ``ValueError``。
        """
        if name not in all_sets():
            raise ValueError(f"没有迁移集合 {name!r}：先建 server/kernel/storage/migrations/{name}/")
        if name != CORE_MIGRATION_SET and name not in self._migration_sets:
            self._migration_sets.append(name)

    def migration_sets(self) -> tuple[str, ...]:
        """要执行的迁移集合：``core`` 在前，然后是各线按声明顺序的。"""
        return (CORE_MIGRATION_SET, *self._migration_sets)

    def on_ready(self, callback: ReadyCallback) -> None:
        """登记就绪回调：资源都打开、接线补齐之后，工作者启动之前，按登记顺序调用。"""
        self._ready.append(callback)

    def _check_unclaimed(self, port_type: type[Any]) -> None:
        """端口还没人交出；有了就抛 ``ValueError``。"""
        claimed = port_type in self._ports or any(
            port_type in r.provides for r in self._resources)
        if claimed:
            raise ValueError(f"端口 {port_type.__name__} 已经有实现了，不能再接一次")

    def resolve(self, port_type: type[Any]) -> object:
        """给 ``Lazy`` 用：收尾之后取已就绪的实现；没就绪抛 ``PortNotReady``。"""
        if not self._finished:
            raise PortNotReady(f"端口 {port_type.__name__} 现在还取不到：compose_all 还没收尾，"
                               "请在处理函数、on_ready 或工作者里再取")
        if port_type not in self._ports:
            raise PortNotReady(f"端口 {port_type.__name__} 还没就绪：它由异步资源提供，"
                               "资源在应用启动时才打开、停机时关掉")
        return self._ports[port_type]

    def provided(self, port_type: type[Any]) -> bool:
        """这个端口有没有人交出：已交出的、资源打开时会交出的都算（平台端口还没交时也算会有）。

        只在收尾时（``on_finish`` 的回调里）或之后问才有定论：组合模块按文件名顺序调用，问的时候
        后面的模块可能还没交。
        """
        return port_type in self._ports or port_type in self.promised_ports()

    def on_finish(self, callback: Callable[[Composer], None]) -> None:
        """登记收尾回调：``finish`` 核对完端口之后同步调用（按登记顺序），可以用 ``provided`` 下定论。"""
        self._finish_callbacks.append(callback)

    def ports(self) -> Mapping[type[Any], object]:
        """已接上的端口（只读视图）。"""
        return dict(self._ports)

    def port(self, port_type: type[Any]) -> Any:
        """取一个端口的实现；没有抛 ``MissingPort``。"""
        try:
            return self._ports[port_type]
        except KeyError:
            raise MissingPort([port_type]) from None

    # ---- 命令、查询、导出 ----

    def register_command(self, spec: CommandSpec) -> None:
        """登记一条命令；重名抛 ``ValueError``。表单与效应的校验在交给总线时做。"""
        if spec.name in self._commands:
            raise ValueError(f"命令 {spec.name} 已经登记过")
        self._commands[spec.name] = spec

    def register_query(self, spec: QuerySpec) -> None:
        """登记一条查询；重名抛 ``ValueError``。"""
        if spec.name in self._queries:
            raise ValueError(f"查询 {spec.name} 已经登记过")
        self._queries[spec.name] = spec

    def commands(self) -> Mapping[str, CommandSpec]:
        """登记的命令，按名字。"""
        return dict(self._commands)

    def queries(self) -> Mapping[str, QuerySpec]:
        """登记的查询，按名字。"""
        return dict(self._queries)

    def register_exportable(self, e: Exportable) -> None:
        """登记一份可导出、可注销的数据（L1 编排导出与注销）。"""
        self._exportables.append(e)

    def register_legacy_importable(self, e: LegacyImportable) -> None:
        """登记一份能从旧数据导入的数据。"""
        self._legacy.append(e)

    def exportables(self) -> tuple[Exportable, ...]:
        """登记的可导出数据，按登记顺序。"""
        return tuple(self._exportables)

    def legacy_importables(self) -> tuple[LegacyImportable, ...]:
        """登记的旧数据导入，按登记顺序。"""
        return tuple(self._legacy)

    # ---- 事件与工作者 ----

    def on_event(self, type: str, handler: Callable[[EventEnvelope], Awaitable[None]],
                 name: str) -> None:
        """登记事件处理器；收尾时交给 ``EventHandlerRegistry``。"""
        self._events.append(EventBinding(type, handler, name))

    def add_worker(self, name: str,
                   coro_factory: Callable[[], Coroutine[Any, Any, None]]) -> None:
        """登记一个常驻工作者；重名抛 ``ValueError``。只在第一版开着时由应用启动。"""
        if name in self._workers:
            raise ValueError(f"工作者 {name} 已经登记过")
        self._workers[name] = coro_factory

    def workers(self) -> Mapping[str, Callable[[], Coroutine[Any, Any, None]]]:
        """登记的工作者，按名字。"""
        return dict(self._workers)

    @asynccontextmanager
    async def run(self) -> AsyncIterator[None]:
        """应用生命周期：核对平台端口 → 打开资源 → 补上接线 → ``on_ready`` → 工作者；退出时倒序收回。

        开关关着时什么都不做。只能跑一次。被 ``require`` 的平台端口还没交出就抛 ``MissingPort``。
        工作者抛异常会取消其余工作者并从这里抛出：出错要响。
        """
        if not self.enabled:
            yield
            return
        if self._running:
            raise RuntimeError("组合根已经在运行，不能再跑一次")
        absent = [t for t in self._required if t in PLATFORM_PORTS and t not in self._ports]
        if absent:
            raise MissingPort(absent)
        self._running = True
        async with AsyncExitStack() as stack:
            for resource in self._resources:
                await self._enter(stack, resource)
            if not self._wired:
                self._wire()
            for callback in self._ready:
                outcome = callback(self)
                if inspect.isawaitable(outcome):
                    await outcome
            async with self._run_workers():
                yield

    async def _enter(self, stack: AsyncExitStack, resource: Resource) -> None:
        """打开一项资源；交出端口的，关掉之前先把端口收回。"""
        value = await stack.enter_async_context(resource.factory(self.server))
        for port_type in resource.provides:
            self._ports[port_type] = value
            stack.callback(self._ports.pop, port_type, None)

    @asynccontextmanager
    async def _run_workers(self) -> AsyncIterator[None]:
        """在这个上下文里跑全部工作者，退出时取消。"""
        if not self._workers:
            yield
            return
        async with anyio.create_task_group() as group:
            for factory in self._workers.values():
                group.start_soon(factory)
            try:
                yield
            finally:
                group.cancel_scope.cancel()

    # ---- 配置 ----

    def config_section(self, name: str) -> LaneSection:
        """这条线的配置段（``v1.<name>``）；不认识的线名抛 ``KeyError``。"""
        return self.v1.section(name)

    # ---- 第二版 ----

    def v2_active(self, segment: str | None = None) -> bool:
        """第二版（及某一段）生效没有：转 ``v2_active(self.v1, self.v2, segment)``。

        Raises:
            KeyError: 不认识的段名（开关关着也一样）。
        """
        return v2_active(self.v1, self.v2, segment)

    def seal_key(self) -> SealKey:
        """第二版的盖戳钥匙（``__init__`` 造的那一把）；只给命令总线与 ``gate.py`` 的真闸门。

        Raises:
            RuntimeError: 第二版没开。
        """
        if self._seal_key is None:
            raise RuntimeError("第二版没开，没有「主人说的」盖戳钥匙")
        return self._seal_key

    def v2_section(self, name: str) -> LaneSection:
        """第二版某一段的配置（``v2.<name>``）；不认识的段名抛 ``KeyError``。"""
        return self.v2.segment(name)

    # ---- 第三版 ----

    def v3_active(self, segment: str | None = None) -> bool:
        """第三版（及某一段）生效没有：转 ``v3_active(self.v1, self.v2, self.v3, segment)``。

        Raises:
            KeyError: 不认识的段名（开关关着也一样）。
        """
        return v3_active(self.v1, self.v2, self.v3, segment)

    def v3_section(self, name: str) -> LaneSection:
        """第三版某一段的配置（``v3.<name>``）；不认识的段名抛 ``KeyError``。"""
        return self.v3.segment(name)

    def extend[T](self, kind: type[T], item: T) -> None:
        """往扩展登记表里登记一项 ``kind`` 种类的扩展（如 ``StewardExtension``）。

        用的一方按登记先后现取（``extensions``），与组合模块的文件名顺序无关。

        Raises:
            RuntimeError: 组合根已收尾，扩展不再收。
        """
        if self._finished:
            raise RuntimeError(f"组合根已收尾，不能再登记 {kind.__name__} 的扩展")
        self._extensions.setdefault(kind, []).append(item)

    def extensions[T](self, kind: type[T]) -> tuple[T, ...]:
        """按登记先后交回 ``kind`` 种类的全部扩展；没登记过交回空元组。"""
        return tuple(self._extensions.get(kind, ()))

    # ---- 收尾 ----

    def _needs(self) -> None:
        """按已登记的内容补上收尾要用的端口。"""
        promised = self.promised_ports()
        has_bus = CommandBus in self._ports or CommandBus in promised
        if (self._commands or self._queries or self.enabled) and not has_bus:
            self.require(Gate)
            if self.v2_active():
                # 收尾时自己造第二版总线：要暂存与时钟（OwnerWords 可缺，缺了一律降级）
                self.require(DeferredStore)
                self.require(WallClock)
        if self._events:
            self.require(EventHandlerRegistry)
        if self.enabled:
            self.require(ScopeIssuer)
            self.require(Storage)

    def finish(self) -> None:
        """检查需要都满足了（同步交出的、资源会交出的、或平台端口），能接的线当场接上；
        缺端口抛 ``MissingPort``。

        命令总线与事件处理器要的端口若由资源提供，接线推迟到 ``run()`` 里资源打开之后。
        """
        self._needs()
        promised = self.promised_ports()
        missing = [t for t in self._required if t not in self._ports and t not in promised]
        if missing:
            raise MissingPort(missing)
        self._finished = True
        for callback in self._finish_callbacks:
            callback(self)
        wiring: set[type[Any]] = set()
        if self._commands or self._queries or self.enabled:
            wiring.add(CommandBus if CommandBus in self._ports or CommandBus in promised else Gate)
        if self._events:
            wiring.add(EventHandlerRegistry)
        if wiring <= set(self._ports):
            self._wire()

    def _wire(self) -> None:
        """把命令、查询交给命令总线，把事件处理器交给登记处；只做一次。"""
        self._wired = True
        if Gate in self._ports or CommandBus in self._ports:
            bus = self._ports.get(CommandBus)
            if bus is None:
                bus = self._make_bus()
                self._ports[CommandBus] = bus
            for spec in self._commands.values():
                cast("CommandBus", bus).register(spec)
            for query in self._queries.values():
                cast("CommandBus", bus).register_query(query)
        if self._events:
            registry = cast("EventHandlerRegistry", self._ports[EventHandlerRegistry])
            for binding in self._events:
                registry.on(binding.type, binding.handler, name=binding.name)


    def _make_bus(self) -> InMemoryCommandBus:
        """造命令总线：第二、三版开着时带暂存、「主人说的」核对、时钟与组合根的盖戳钥匙。"""
        gate = cast("Gate", self._ports[Gate])
        if not self.v2_active():
            return InMemoryCommandBus(gate)
        return InMemoryCommandBus(
            gate, deferred=cast("DeferredStore", self._ports[DeferredStore]),
            owner_words=cast("OwnerWords | None", self._ports.get(OwnerWords)),
            clock=cast("WallClock", self._ports[WallClock]), seal_key=self.seal_key(), v2=True,
            v3=self.v3_active(), blobs=lambda: cast("Storage", self._ports[Storage]).blobs)


def lane_modules() -> list[str]:
    """``server/composition/`` 下的模块，按文件名顺序（不含以 ``_`` 开头的）。"""
    return [f"{__name__}.{m.name}" for m in sorted(pkgutil.iter_modules(__path__),
                                                   key=lambda m: m.name)
            if not m.name.startswith("_")]


def import_event_modules() -> list[str]:
    """导入 ``server/contexts`` 与 ``server/kernel`` 下全部的 ``events.py``，返回导入的模块名。

    事件类型在各自的 ``events.py`` 里用 ``@event_type`` 登记；按文件系统找，而不是靠哪个模块碰巧
    先导入了它。按模块名排序，结果稳定。
    """
    root = Path(__file__).resolve().parent.parent
    names = sorted(
        ".".join(path.relative_to(root.parent).with_suffix("").parts)
        for base in ("contexts", "kernel")
        for path in (root / base).rglob("events.py")
        if "__pycache__" not in path.parts)
    for name in names:
        importlib.import_module(name)
    return names


def _call_compose(composer: Composer, modules: Sequence[str]) -> None:
    """按给的顺序调各模块的 ``compose(composer)``；没有 ``compose`` 抛 ``TypeError``。"""
    for path in modules:
        module = importlib.import_module(path)
        compose = getattr(module, "compose", None)
        if compose is None:
            raise TypeError(f"组合模块 {path} 没有 compose(composer) 函数")
        compose(composer)


def declared_migration_sets(config: ServerConfig) -> tuple[str, ...]:
    """各线声明的迁移集合（``core`` 在前）：调一遍全部组合模块，但不收尾、不检查端口。

    ``xuanpu migrate`` 用它：迁移时各线的端口未必都接得齐（比如闸门那条线还没做），但表要先建好。
    组合模块的 ``compose`` 是同步的、不连任何东西，所以这里调一遍没有副作用。
    """
    composer = Composer(config.v1, server=config, v2=config.v2, v3=config.v3)
    _call_compose(composer, lane_modules())
    return composer.migration_sets()


def compose_all(config: ServerConfig, *, modules: Sequence[str] | None = None,
                overrides: Mapping[type[Any], object] | None = None) -> Composer:
    """按文件名顺序调各线的 ``compose(composer)``，收尾检查端口并接上命令与事件。

    Args:
        config: 完整配置。
        modules: 要调的模块路径；不给就是 ``server/composition/`` 下的全部模块——但开关关着时
            一个都不调（什么都不接）。给了就照调，测试用它接上假实现。
        overrides: 先交出的端口实现；模块之后对这些端口的提供一律跳过，覆盖的实现胜出。

    Raises:
        MissingPort: 有端口被 ``require`` 了却没人实现。
    """
    composer = Composer(config.v1, server=config, overrides=overrides, v2=config.v2, v3=config.v3)
    if modules is None:
        modules = lane_modules() if config.v1.enabled else []
    if modules:
        import_event_modules()
    _call_compose(composer, modules)
    composer.finish()
    return composer
