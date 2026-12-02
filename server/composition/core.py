"""组合模块 ``core``：核心存储（W0b）——文档、事件日志、全文索引与对象。

按 ``v1.core`` 配置登记一项异步资源，打开后同时作为 ``Storage``、``EventReader``、``OwnerInventory``
三个端口的实现（三份存储都同时实现这三样）；再登记文档与事件的 ``Exportable``（导出与注销用）。
SQLite 打开时把 ``core`` 与各线声明的迁移集合（``composer.migration_set``）一起迁到最新；Postgres
的表由 ``xuanpu migrate`` 用迁移角色建，对象字节存在平台的对象存储（平台端口 ``ObjectStore``）里。

``EventSubscriber``、``EventHandlerRegistry`` 的真实现（持久的分发器）归 L3，这里不接。
"""

from __future__ import annotations

from contextlib import asynccontextmanager
from typing import TYPE_CHECKING, cast

from server.kernel.clock import WallClock
from server.kernel.events.clock import utc_now
from server.kernel.events.ports import EventReader
from server.kernel.export import DocumentExportable
from server.kernel.storage.objectstore import ObjectStore
from server.kernel.storage.opening import open_core_storage
from server.kernel.storage.ports import OwnerInventory, Storage

if TYPE_CHECKING:
    from collections.abc import AsyncIterator

    from server.composition import Composer, Lazy
    from server.kernel.config import ServerConfig
    from server.kernel.config_sections.core import CoreSection
    from server.kernel.export import ExportSink
    from server.kernel.scope import Scope


class CoreExportable:
    """核心存储的 ``Exportable``：存储打开之后才造出 ``DocumentExportable`` 并转给它。"""

    name = "documents"

    def __init__(self, storage: Lazy[Storage]) -> None:
        """记下延迟取的存储（资源打开后才有）。"""
        self._storage = storage

    def _target(self) -> DocumentExportable:
        """用已打开的存储造导出器（它同时是事件读取与清单）。"""
        storage = self._storage.get()
        return DocumentExportable(storage, events=cast("EventReader", storage),
                                  inventory=cast("OwnerInventory", storage))

    async def export(self, scope: Scope, sink: ExportSink) -> None:
        """导出这位主人的文档与事件。"""
        await self._target().export(scope, sink)

    async def erase(self, scope: Scope) -> None:
        """删掉这位主人的文档、索引、对象与事件。"""
        await self._target().erase(scope)


def compose(composer: Composer) -> None:
    """登记核心存储资源、它的导出与墙上时钟（``WallClock``，测试可经 ``overrides`` 换掉）。"""
    composer.provide(WallClock, utc_now)
    section = cast("CoreSection", composer.config_section("core"))
    objects: Lazy[ObjectStore] | None = (
        composer.require(ObjectStore) if section.backend == "postgres" else None)

    @asynccontextmanager
    async def open_storage(config: ServerConfig) -> AsyncIterator[Storage]:
        """资源打开时按配置打开核心存储；迁移集合此时各线都已声明完。"""
        async with open_core_storage(
                section, data_dir=config.data_dir, migration_sets=composer.migration_sets(),
                objects=None if objects is None else objects.get()) as storage:
            yield storage

    composer.add_resource("core.storage", open_storage,
                          provides=(Storage, EventReader, OwnerInventory))
    composer.register_exportable(CoreExportable(composer.require(Storage)))
