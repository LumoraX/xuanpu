"""事务用到的端口，装在一个值对象里交给命令、查询与到点处理。

组合模块里 ``PortsFn`` 是缓存过的工厂：第一次调用时才从 ``Composer`` 取（命令总线在组合收尾后
才有），所以各处拿的是工厂而不是端口包本身；测试里由 ``tests/server/agenda/harness.py`` 直接造。
"""

from __future__ import annotations

from dataclasses import dataclass
from typing import TYPE_CHECKING

if TYPE_CHECKING:
    from collections.abc import Callable
    from datetime import datetime

    from server.kernel.commands import CommandBus
    from server.kernel.config_sections.agenda import AgendaSection
    from server.kernel.connectors.sources import SourceDirectory
    from server.kernel.gate.ports import UndoRegistry
    from server.kernel.notify.ports import Notifier
    from server.kernel.owner.ports import OwnerProfiles
    from server.kernel.scope import ScopeIssuer
    from server.kernel.storage.ports import Storage
    from server.kernel.workflow.ports import Scheduler


@dataclass(frozen=True)
class AgendaPorts:
    """事务用到的全部端口与配置。

    Attributes:
        storage: 通用文档存储（写只经 ``unit_of_work``）。
        bus: 命令总线（``AgendaApi`` 的写入口经它派发，闸门、留痕、撤回在那里做一次）。
        undo: 撤回登记处。
        scheduler: 定时器（提醒、承诺、同步重试）。
        notifier: 通知（提醒到点、承诺到期）。
        sources: 外部来源目录（以哪一家为准、读哪几家）。
        profiles: 主人资料（时区、邮箱、显示名）。
        issuer: 作用域签发器（到点处理时签系统作用域）。
        clock: 当前时间（带时区）。
        settings: ``v1.agenda`` 配置段。
    """

    storage: Storage
    bus: CommandBus
    undo: UndoRegistry
    scheduler: Scheduler
    notifier: Notifier
    sources: SourceDirectory
    profiles: OwnerProfiles
    issuer: ScopeIssuer
    clock: Callable[[], datetime]
    settings: AgendaSection


type PortsFn = Callable[[], AgendaPorts]
"""取端口包的工厂：组合模块里第一次调用时才从 ``Composer`` 取，之后用缓存。"""


__all__ = ["AgendaPorts", "PortsFn"]
