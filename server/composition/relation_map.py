"""组合模块 ``relation_map``：第 3 波 N5（关系版图）。段关着时什么都不登记。

段开关是 ``v2.relation_map.enabled``，生效还要第一版与第二版总开关都开着（``Composer.v2_active``）。生效时：

- 交出 ``Embedder``（``OwnerEmbedder``，主人自己的 OpenAI 密钥）与 ``VectorIndex``（按核心存储的后端：
  Postgres、SQLite 或内存版）；测试与评测可经 ``overrides`` 换成假实现；
- 声明迁移集合 ``memory_vector``；登记 ``memory_vector`` 的 ``Exportable``（注销删向量）；
- 登记命令 ``memory.link``、``memory.unlink``、``memory.resolve_contradiction``（及撤回用的
  ``memory.reopen_contradiction``），查询 ``memory.related``、``memory.contradictions``、
  ``memory.semantic_status``；
- 登记建索引的事件处理器，启动后给还没有索引状态的主人回填；
- 管家侧：登记 ``RelationMapExtension``（对照版图）。

记忆服务本身（投影、语义检索）由组合模块 ``memory`` 按同一个段开关接（见 ``memory.py``）。
"""

from __future__ import annotations

from typing import TYPE_CHECKING, cast

from server.composition._clock import clock_of
from server.contexts.memory.api import MemoryApi
from server.contexts.memory.application.map_commands import MapCommands
from server.contexts.memory.application.map_rebuild import MapRebuild
from server.contexts.memory.application.service import MemoryService
from server.contexts.memory.application.vector_handlers import (
    HANDLER,
    SUBSCRIBED,
    VectorHandlers,
    backfill_all,
)
from server.contexts.memory.application.vector_sweep import VectorSweep
from server.contexts.memory.forms_map import map_command_specs, map_query_specs
from server.kernel.gate.ports import Gate, UndoRegistry
from server.kernel.models.embedding import OwnerEmbedder
from server.kernel.models.keys import ProviderSettings
from server.kernel.models.ports import Embedder, EmbeddingUnavailable, UsageBudget
from server.kernel.models.providers import ProviderEgress, TaifengEgress, load_presets
from server.kernel.models.usage import UsageLedger
from server.kernel.owner.ports import OwnerProfiles
from server.kernel.scope import ScopeIssuer
from server.kernel.secrets import SecretVault
from server.kernel.storage.ports import Storage
from server.kernel.storage.vector import InMemoryVectorIndex, VectorIndex
from server.kernel.storage.vector_cache import MatrixCache
from server.kernel.workflow.ports import Scheduler

if TYPE_CHECKING:
    from collections.abc import Callable, Sequence

    from server.composition import Composer
    from server.kernel.config_sections.core import CoreSection
    from server.kernel.config_sections.usage import UsageSection
    from server.kernel.config_sections.v2_relation_map import RelationMapSection
    from server.kernel.models.ports import Vector
    from server.kernel.scope import Label, Scope
    from server.kernel.storage.vector import VectorHit

SEGMENT = "relation_map"


def section_of(composer: Composer) -> RelationMapSection:
    """本线的配置段。"""
    return cast("RelationMapSection", composer.v2_section(SEGMENT))


class IndexFacade:
    """``VectorIndex`` 的外壳：第一次用时按核心存储的后端造真实现（存储是资源，打开后才有）。"""

    def __init__(self, composer: Composer, section: RelationMapSection) -> None:
        """记下存储（延迟取）与配置。"""
        self._composer = composer
        self._storage = composer.require(Storage)
        self._section = section
        self._index: VectorIndex | None = None

    def get(self) -> VectorIndex:
        """造（或取已造好的）向量索引。"""
        if self._index is None:
            self._index = self._build()
        return self._index

    def _build(self) -> VectorIndex:
        """Postgres、SQLite 各用自己的实现；内存存储用内存版。"""
        storage = self._storage.get()
        rows, cache = self._section.vector_max_rows, MatrixCache(
            self._section.cache_max_mb * 1024 * 1024)
        from server.kernel.storage.postgres import PostgresStorage
        from server.kernel.storage.sqlite import SqliteStorage
        if isinstance(storage, PostgresStorage):
            from server.kernel.storage.opening import core_namespace
            from server.kernel.storage.vector_postgres import PostgresVectorIndex
            core = cast("CoreSection", self._composer.config_section("core"))
            return PostgresVectorIndex.of(storage, core_namespace(core), max_rows=rows,
                                          cache=cache)
        if isinstance(storage, SqliteStorage):
            from server.kernel.storage.vector_sqlite import SqliteVectorIndex
            return SqliteVectorIndex.of(storage, max_rows=rows, cache=cache)
        return InMemoryVectorIndex(max_rows=rows)

    async def upsert(self, scope: Scope, namespace: str, id: str, vector: Vector, *,  # noqa: A002
                     model: str, label: Label) -> None:
        """转调。"""
        await self.get().upsert(scope, namespace, id, vector, model=model, label=label)

    async def delete(self, scope: Scope, namespace: str, id: str) -> None:  # noqa: A002
        """转调。"""
        await self.get().delete(scope, namespace, id)

    async def search(self, scope: Scope, namespace: str, vector: Vector, *, model: str,
                     limit: int = 20) -> list[VectorHit]:
        """转调。"""
        return await self.get().search(scope, namespace, vector, model=model, limit=limit)

    async def count(self, scope: Scope, namespace: str) -> int:
        """转调。"""
        return await self.get().count(scope, namespace)

    async def erase(self, scope: Scope) -> None:
        """注销：转调真实现的 ``erase``。"""
        await self.get().erase(scope)  # type: ignore[attr-defined]


class _EmbedderFacade:
    """``Embedder`` 的外壳：第一次用时造 ``OwnerEmbedder``（存储、保管库是资源，打开后才有）。

    出口被换成了别的实现（测试、评测的假出口）时不造真实现、当作不可用：``OwnerEmbedder`` 用 ``httpx``
    直接出网，换了出口还照发就是绕过它出了真网。要用的端口有缺（只组合了一部分模块）同样当作不可用。
    """

    _NEEDS = (Storage, SecretVault, OwnerProfiles, UsageBudget, Gate)

    def __init__(self, composer: Composer, section: RelationMapSection) -> None:
        """记下组合根与配置；端口用到时才取。"""
        self._composer = composer
        self._section = section
        self._real: OwnerEmbedder | None = None

    def get(self) -> OwnerEmbedder | None:
        """造（或取已造好的）真实现；不该出网或端口不全时为 None。"""
        if self._real is not None:
            return self._real
        ports = self._composer.ports()
        egress = ports.get(ProviderEgress)
        if egress is not None and not isinstance(egress, TaifengEgress):
            return None
        if any(t not in ports for t in self._NEEDS):
            return None
        storage, vault, profiles, budget, gate = (ports[t] for t in self._NEEDS)
        now = clock_of(self._composer)
        usage = cast("UsageSection", self._composer.config_section("usage"))
        self._real = OwnerEmbedder(
            settings=ProviderSettings(storage, vault, load_presets(), clock=now),  # type: ignore[arg-type]
            ledger=UsageLedger(storage, profiles, clock=now),  # type: ignore[arg-type]
            budget=budget, gate=gate,  # type: ignore[arg-type]
            egress=egress if egress is not None else TaifengEgress(),
            allow_private_base_url=usage.allow_private_base_url,
            dims=self._section.vector_dims,
            timeout_seconds=max(self._section.embed_timeout_seconds, 10.0))
        return self._real

    async def available(self, scope: Scope) -> bool:
        """转调；没有真实现为假。"""
        real = self.get()
        return real is not None and await real.available(scope)

    async def model(self, scope: Scope) -> str | None:
        """转调；没有真实现为 None。"""
        real = self.get()
        return None if real is None else await real.model(scope)

    async def embed(self, scope: Scope, texts: Sequence[str], *, purpose: object) -> list[Vector]:
        """转调；没有真实现抛 ``EmbeddingUnavailable``。"""
        real = self.get()
        if real is None:
            raise EmbeddingUnavailable("这里不提供语义检索")
        return await real.embed(scope, texts, purpose=purpose)  # type: ignore[arg-type]


def provide_ports(composer: Composer) -> None:
    """段生效时交出 ``Embedder`` 与 ``VectorIndex``（``memory.py`` 先于本模块组合时也要它们）。"""
    if not composer.v2_active(SEGMENT) or composer.provided(VectorIndex):
        return
    section = section_of(composer)
    composer.provide(VectorIndex, IndexFacade(composer, section))
    composer.provide(Embedder, _EmbedderFacade(composer, section))


def compose(composer: Composer) -> None:
    """第 3 波 N5 的组合模块；段关着时什么都不登记。"""
    if not composer.v2_active(SEGMENT):
        return
    provide_ports(composer)
    composer.migration_set("memory_vector")
    memory = composer.require(MemoryApi)

    def service() -> MemoryService:
        """组合根里的记忆真实现（段开着时投影与语义索引都接好了）。"""
        svc = memory.get()
        if not isinstance(svc, MemoryService):
            raise RuntimeError("关系版图要记忆的真实现")
        return svc

    commands = MapCommands(service=service, undo=composer.require(UndoRegistry).get)
    for spec in map_command_specs(commands):
        composer.register_command(spec)
    for query in map_query_specs(service):
        composer.register_query(query)
    _vector_work(composer, service)
    add_extension(composer)


def _vector_work(composer: Composer, service: Callable[[], MemoryService]) -> None:
    """建索引的定时工作、事件处理器与启动回填。"""
    storage = composer.require(Storage)
    issuer = composer.require(ScopeIssuer)
    scheduler = composer.require(Scheduler)
    profiles = composer.require(OwnerProfiles)
    holder: list[VectorSweep] = []

    def sweep() -> VectorSweep:
        """第一次用时造（记忆服务与端口都是延迟取的）。"""
        if not holder:
            svc = service()
            if svc.vector_hooks is None or svc.semantic_search is None \
                    or svc.projection is None:
                raise RuntimeError("段开着但记忆没接语义索引")
            holder.append(VectorSweep(
                storage=storage.get, vectors=svc.vector_hooks, maps=svc.projection.maps,
                deps=svc.semantic_search.deps, scheduler=scheduler.get,
                clock=clock_of(composer), profiles=profiles.get))
        return holder[0]

    rebuilt: list[MapRebuild] = []

    def rebuild() -> MapRebuild:
        """投影重建（第一次用时造）。"""
        if not rebuilt:
            svc = service()
            if svc.projection is None:
                raise RuntimeError("段开着但记忆没接投影")
            rebuilt.append(MapRebuild(storage=storage.get, projection=svc.projection,
                                      scheduler=scheduler.get, clock=clock_of(composer)))
        return rebuilt[0]

    handlers = VectorHandlers(sweep=sweep, rebuild=rebuild, issuer=issuer.get)
    for event in SUBSCRIBED:
        composer.on_event(event, handlers, HANDLER)

    async def ready(c: Composer) -> None:
        """启动后回填。"""
        await backfill_all(storage.get, sweep(), rebuild(), issuer.get)

    composer.on_ready(ready)


def add_extension(composer: Composer) -> None:
    """管家扩展 ``relation_map``：段生效才登记（管家扩展契约的 ``register`` 钩子也走这里）。"""
    if not composer.v2_active(SEGMENT):
        return
    from server.contexts.steward.extensions import StewardExtension
    from server.contexts.steward.mapping.extension import RelationMapExtension

    composer.extend(StewardExtension, RelationMapExtension(
        memory=composer.require(MemoryApi).get, clock=clock_of(composer),
        context_timeout_seconds=section_of(composer).context_timeout_seconds))
