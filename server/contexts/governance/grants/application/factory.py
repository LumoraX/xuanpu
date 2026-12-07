"""把长期授权的服务、查找器与定时接在一起（组合模块与测试共用）。"""

from __future__ import annotations

from typing import TYPE_CHECKING

from server.contexts.governance.grants.application.lookup import GrantMatcher
from server.contexts.governance.grants.application.service import GrantsService
from server.contexts.governance.grants.application.timers import GrantTimers

if TYPE_CHECKING:
    from collections.abc import Callable, Mapping
    from datetime import datetime

    from server.contexts.agenda.api import AgendaApi
    from server.contexts.governance.grants.domain.model import GrantLimits
    from server.contexts.memory.api import MemoryApi
    from server.kernel.owner.ports import OwnerProfiles
    from server.kernel.storage.ports import Storage
    from server.kernel.workflow.ports import Scheduler


def build_service(*, storage: Callable[[], Storage], agenda: Callable[[], AgendaApi],
                  memory: Callable[[], MemoryApi], profiles: Callable[[], OwnerProfiles],
                  scheduler: Callable[[], Scheduler],
                  catalog: Callable[[], Mapping[str, frozenset[str]]],
                  clock: Callable[[], datetime], limits: GrantLimits,
                  allow_peer: bool = False) -> GrantsService:
    """造一个 ``GrantsService``（同时满足 ``GrantsApi`` 与 ``GrantLookup``）。"""
    matcher = GrantMatcher(storage=storage, agenda=agenda, memory=memory, profiles=profiles,
                           allow_peer=allow_peer)
    return GrantsService(storage=storage, matcher=matcher,
                         timers=GrantTimers(scheduler, limits), catalog=catalog, clock=clock,
                         limits=limits, allow_peer=allow_peer)


def oc_catalog(names: frozenset[str]) -> Mapping[str, frozenset[str]]:
    """只知道 OC 命令名、不知道各自效应时的目录：每个名字两种效应都认（契约钩子用）。"""
    both = frozenset({"outward", "commitment"})
    return dict.fromkeys(names, both)


__all__ = ["build_service", "oc_catalog"]
