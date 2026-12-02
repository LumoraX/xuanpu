"""组合模块 ``memory``：记忆（L7）：记什么、怎么检索、怎么忘。

交出 ``MemoryApi`` 的真实现 ``MemoryService``；登记本线的命令（含撤回用的反向命令）与查询、
``Exportable``（``memory``）、「忘掉之后丢弃撤回快照」的事件处理器；声明迁移集合 ``memory``
（第一版只用通用文档存储，集合留空）。上限取配置段 ``v1.memory``。
"""

from __future__ import annotations

from datetime import UTC, datetime
from typing import TYPE_CHECKING, cast

from server.contexts.memory import events as _events  # noqa: F401 —— 导入即登记事件类型
from server.contexts.memory.adapters.export import MemoryExportable
from server.contexts.memory.api import MemoryApi
from server.contexts.memory.application import Limits
from server.contexts.memory.application.commands import MemoryCommands
from server.contexts.memory.application.handlers import DISCARD_ACTOR, DiscardForgotten
from server.contexts.memory.application.service import MemoryService
from server.contexts.memory.forms import command_specs, query_specs
from server.contexts.vault.api import VaultApi
from server.kernel.connectors.sources import SourceDirectory
from server.kernel.gate.ports import UndoRegistry
from server.kernel.scope import ScopeIssuer
from server.kernel.storage.ports import Storage

if TYPE_CHECKING:
    from server.composition import Composer
    from server.kernel.config_sections.memory import MemorySection

FORGOTTEN_EVENT = "memory.AssertionForgotten"


def _now() -> datetime:
    """带时区的当前时间。"""
    return datetime.now(UTC)


def compose(composer: Composer) -> None:
    """把记忆接进组合根。"""
    section = cast("MemorySection", composer.config_section("memory"))
    storage = composer.require(Storage).get
    undo = composer.require(UndoRegistry).get
    issuer = composer.require(ScopeIssuer).get
    service = MemoryService(
        storage=storage, clock=_now,
        limits=Limits(max_entities=section.max_entities, max_assertions=section.max_assertions),
        vault=composer.require(VaultApi).get, sources=composer.require(SourceDirectory).get)
    composer.provide(MemoryApi, service)
    commands = MemoryCommands(service=lambda: service, undo=undo)
    for spec in command_specs(commands):
        composer.register_command(spec)
    for query in query_specs(lambda: service):
        composer.register_query(query)
    composer.register_exportable(MemoryExportable(storage=storage))
    composer.on_event(FORGOTTEN_EVENT, DiscardForgotten(undo=undo, issuer=issuer),
                      DISCARD_ACTOR)
    composer.migration_set("memory")
