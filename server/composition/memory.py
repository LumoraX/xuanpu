"""组合模块 ``memory``：记忆（L7）：记什么、怎么检索、怎么忘。

交出 ``MemoryApi`` 的真实现 ``MemoryService``；登记本线的命令（含撤回用的反向命令）与查询、
``Exportable``（``memory``）、「忘掉之后丢弃撤回快照」的事件处理器；声明迁移集合 ``memory``
（第一版只用通用文档存储，集合留空）。上限取配置段 ``v1.memory``。

资料库（``VaultApi``）是可选的：主干上还没有它的真实现时照样组合得起来，只有「从资料库的文件导入」
（vCard / CSV、笔记）用到它时抛 ``VaultUnavailable``（HTTP 503，给主人看的一句话），不悄悄当作空。

第二版 ``relation_map`` 段生效时（N5）：记忆服务在账本事务里维护关系、矛盾与向量标记三样投影，语义检索
接上 ``VectorIndex`` 与 ``Embedder``（由组合模块 ``relation_map`` 交出），导出多两个文件。段关着时与
第一版逐字相同。
"""

from __future__ import annotations

from typing import TYPE_CHECKING, Any, cast

from server.composition._clock import clock_of
from server.contexts.memory import events as _events  # noqa: F401 —— 导入即登记事件类型
from server.contexts.memory.adapters.export import MemoryExportable
from server.contexts.memory.adapters.vector_export import VectorExportable
from server.contexts.memory.api import MemoryApi
from server.contexts.memory.application import Limits
from server.contexts.memory.application.commands import MemoryCommands
from server.contexts.memory.application.handlers import DISCARD_ACTOR, DiscardForgotten
from server.contexts.memory.application.semantic import VectorDeps
from server.contexts.memory.application.service import MemoryService
from server.contexts.memory.domain.errors import VaultUnavailable
from server.contexts.memory.forms import command_specs, query_specs
from server.contexts.vault.api import VaultApi
from server.kernel.connectors.sources import SourceDirectory
from server.kernel.gate.ports import UndoRegistry
from server.kernel.models.ports import Embedder, UsageBudget
from server.kernel.scope import ScopeIssuer
from server.kernel.storage.ports import Storage
from server.kernel.storage.vector import VectorIndex

if TYPE_CHECKING:
    from collections.abc import Callable

    from server.composition import Composer
    from server.kernel.config_sections.memory import MemorySection

FORGOTTEN_EVENT = "memory.AssertionForgotten"


def _optional_vault(composer: Composer) -> Callable[[], VaultApi]:
    """资料库的延迟取法：用到时才看组合根里有没有；没有抛 ``VaultUnavailable``。"""

    def get() -> VaultApi:
        """当前组合根里的资料库。"""
        port = composer.ports().get(VaultApi)
        if port is None:
            raise VaultUnavailable
        return cast("VaultApi", port)

    return get


def _map_options(composer: Composer) -> dict[str, Any]:
    """关系版图段生效时记忆服务多收的参数：投影、最多几跳、语义索引的端口与参数。"""
    from server.composition.relation_map import provide_ports, section_of

    provide_ports(composer)
    lane = section_of(composer)
    return {"relation_map": True, "max_hops": lane.max_hops, "vectors": VectorDeps(
        index=composer.require(VectorIndex).get, embedder=composer.require(Embedder).get,
        budget=composer.require(UsageBudget).get, max_rows=lane.vector_max_rows,
        min_score=lane.semantic_min_score,
        # 向量化的时限比管家取上下文的硬超时短：超了这一次退回文字，整块上下文不至于一起超时
        embed_timeout_seconds=min(lane.embed_timeout_seconds, lane.context_timeout_seconds / 2),
        batches_per_run=lane.index_batches_per_run)}


def _vector_index(composer: Composer, mapped: bool) -> Callable[[], Any]:
    """向量索引的取法：段开着用组合根交出的端口；关着用一个不登记的外壳（只删不建）。"""
    from server.composition.relation_map import IndexFacade, provide_ports, section_of

    if mapped:
        provide_ports(composer)
        return composer.require(VectorIndex).get
    facade = IndexFacade(composer, section_of(composer))
    return lambda: facade


def compose(composer: Composer) -> None:
    """把记忆接进组合根。"""
    section = cast("MemorySection", composer.config_section("memory"))
    storage = composer.require(Storage).get
    undo = composer.require(UndoRegistry).get
    issuer = composer.require(ScopeIssuer).get
    now = clock_of(composer)
    mapped = composer.v2_active("relation_map")
    index = _vector_index(composer, mapped)
    service = MemoryService(
        storage=storage, clock=now,
        limits=Limits(max_entities=section.max_entities, max_assertions=section.max_assertions),
        vault=_optional_vault(composer), sources=composer.require(SourceDirectory).get,
        **(_map_options(composer) if mapped else {"erase_index": index}))
    composer.provide(MemoryApi, service)
    commands = MemoryCommands(service=lambda: service, undo=undo)
    for spec in command_specs(commands):
        composer.register_command(spec)
    for query in query_specs(lambda: service):
        composer.register_query(query)
    composer.register_exportable(MemoryExportable(storage=storage, relation_map=mapped))
    # 向量的注销不看段开没开：开过又关的主人注销时照样删干净（表不在就没什么可删）
    composer.register_exportable(VectorExportable(index))  # 三份实现与外壳都另交 erase
    composer.on_event(FORGOTTEN_EVENT, DiscardForgotten(undo=undo, issuer=issuer),
                      DISCARD_ACTOR)
    composer.migration_set("memory")
