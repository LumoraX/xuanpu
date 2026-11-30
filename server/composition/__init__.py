"""组合根：第一版各线把自己的实现接到端口上（规范第 10 节）。

每条有后端的线在 ``server/composition/<线>.py`` 里写一个 ``compose(composer)``：用 ``provide``
交出自己实现的端口，用 ``require`` 声明要用的端口，用 ``register_command`` 等登记命令、查询、事件
处理器与工作者。``compose_all`` 按文件名顺序调用它们，最后一次性检查：被 ``require`` 的端口
都有实现，缺了就抛 ``MissingPort`` 并说出缺的每一个——启动失败，不带着窟窿跑。

收尾时 ``compose_all`` 还做三件事：

- 命令总线：已有人 ``provide`` 了 ``CommandBus`` 就用它，否则要 ``Gate`` 并用它造一条
  ``InMemoryCommandBus``；把登记的命令与查询交给总线，并把总线作为 ``CommandBus`` 端口交出。
- 事件处理器：有人 ``on_event`` 时要 ``EventHandlerRegistry``，把处理器交给它。
- 第一版开着时 ``/v2`` 要用的端口：``ScopeIssuer``（认主人）与 ``Storage``（存上传的文件）。

开关（``v1.enabled``）关着时 ``compose_all`` 不调任何线的模块，什么都不接、不启动工作者，
``/v2`` 下一律 404。测试用 ``modules=`` 指定要调的模块（如 ``tests.fakes.composition`` 把全部端口
接上假实现）；``server`` 下的代码不 import ``tests``，所以假实现的接线不放在本包里。
"""

from __future__ import annotations

import importlib
import pkgutil
from collections.abc import Awaitable, Callable  # noqa: TC003 —— dataclass 字段标注
from contextlib import asynccontextmanager
from dataclasses import dataclass
from typing import TYPE_CHECKING, Any, cast

import anyio

from server.kernel.commands import CommandBus, CommandSpec, InMemoryCommandBus, QuerySpec
from server.kernel.events.ports import EventHandlerRegistry
from server.kernel.gate.ports import Gate
from server.kernel.scope import ScopeIssuer
from server.kernel.storage.ports import Storage

if TYPE_CHECKING:
    from collections.abc import AsyncIterator, Coroutine, Mapping, Sequence

    from server.kernel.config import ServerConfig
    from server.kernel.config_sections import LaneSection, V1Config
    from server.kernel.events.envelope import EventEnvelope
    from server.kernel.export import Exportable, LegacyImportable

__all__ = ["Composer", "EventBinding", "MissingPort", "compose_all", "lane_modules"]


class MissingPort(RuntimeError):  # noqa: N818 —— 名字由规范定
    """有端口被 ``require`` 了却没人 ``provide``：启动失败。

    Attributes:
        missing: 缺的端口类型，按名字排序。
    """

    def __init__(self, missing: Sequence[type[Any]]) -> None:
        """记下缺的端口，错误信息里逐个说出名字。"""
        self.missing = tuple(sorted(missing, key=lambda t: t.__name__))
        names = "、".join(t.__name__ for t in self.missing)
        super().__init__(f"组合根缺少端口的实现：{names}")


@dataclass(frozen=True)
class EventBinding:
    """一条事件处理器登记：事件类型、处理函数、处理器名字。"""

    type: str
    handler: Callable[[EventEnvelope], Awaitable[None]]
    name: str


class Composer:
    """组合根：收集各线交出的端口实现、声明的需要、命令、查询、事件处理器与工作者。

    端口以类型为键（通常是 ``Protocol``）；同一端口只能 ``provide`` 一次。``config_section``
    取 ``v1`` 里这条线的配置段。
    """

    def __init__(self, v1: V1Config, *, server: ServerConfig | None = None) -> None:
        """注入第一版配置；``server`` 是完整配置（线要用数据目录等时取），测试可不给。"""
        self.v1 = v1
        self._server = server
        self._ports: dict[type[Any], object] = {}
        self._required: dict[type[Any], None] = {}
        self._commands: dict[str, CommandSpec] = {}
        self._queries: dict[str, QuerySpec] = {}
        self._exportables: list[Exportable] = []
        self._legacy: list[LegacyImportable] = []
        self._events: list[EventBinding] = []
        self._workers: dict[str, Callable[[], Coroutine[Any, Any, None]]] = {}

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
        """交出一个端口的实现；同一端口交两次抛 ``ValueError``。"""
        if port_type in self._ports:
            raise ValueError(f"端口 {port_type.__name__} 已经有实现了，不能再接一次")
        self._ports[port_type] = impl

    def require(self, port_type: type[Any]) -> None:
        """声明要用一个端口；``compose_all`` 收尾时检查有没有人交出实现。"""
        self._required[port_type] = None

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
    async def run_workers(self) -> AsyncIterator[None]:
        """在这个上下文里跑全部工作者，退出时取消；开关关着时什么都不启动。

        工作者抛异常会取消其余工作者并从这里抛出：出错要响，不悄悄停掉。
        """
        if not self.enabled or not self._workers:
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

    # ---- 收尾 ----

    def _needs(self) -> None:
        """按已登记的内容补上收尾要用的端口。"""
        if (self._commands or self._queries or self.enabled) and CommandBus not in self._ports:
            self.require(Gate)
        if self._events:
            self.require(EventHandlerRegistry)
        if self.enabled:
            self.require(ScopeIssuer)
            self.require(Storage)

    def finish(self) -> None:
        """检查需要都满足了，再把命令、查询与事件处理器接上；缺端口抛 ``MissingPort``。"""
        self._needs()
        missing = [t for t in self._required if t not in self._ports]
        if missing:
            raise MissingPort(missing)
        if Gate in self._ports or CommandBus in self._ports:
            bus = self._ports.get(CommandBus)
            if bus is None:
                bus = InMemoryCommandBus(cast("Gate", self._ports[Gate]))
                self._ports[CommandBus] = bus
            for spec in self._commands.values():
                cast("CommandBus", bus).register(spec)
            for query in self._queries.values():
                cast("CommandBus", bus).register_query(query)
        if self._events:
            registry = cast("EventHandlerRegistry", self._ports[EventHandlerRegistry])
            for binding in self._events:
                registry.on(binding.type, binding.handler, name=binding.name)


def lane_modules() -> list[str]:
    """``server/composition/`` 下的模块，按文件名顺序（不含以 ``_`` 开头的）。"""
    return [f"{__name__}.{m.name}" for m in sorted(pkgutil.iter_modules(__path__),
                                                   key=lambda m: m.name)
            if not m.name.startswith("_")]


def compose_all(config: ServerConfig, *, modules: Sequence[str] | None = None) -> Composer:
    """按文件名顺序调各线的 ``compose(composer)``，收尾检查端口并接上命令与事件。

    Args:
        config: 完整配置。
        modules: 要调的模块路径；不给就是 ``server/composition/`` 下的全部模块——但开关关着时
            一个都不调（什么都不接）。给了就照调，测试用它接上假实现。

    Raises:
        MissingPort: 有端口被 ``require`` 了却没人实现。
    """
    composer = Composer(config.v1, server=config)
    if modules is None:
        modules = lane_modules() if config.v1.enabled else []
    for path in modules:
        module = importlib.import_module(path)
        compose = getattr(module, "compose", None)
        if compose is None:
            raise TypeError(f"组合模块 {path} 没有 compose(composer) 函数")
        compose(composer)
    composer.finish()
    return composer
