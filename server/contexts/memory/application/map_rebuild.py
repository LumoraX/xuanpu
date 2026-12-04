"""关系与矛盾投影的重建（全分支评审阻塞 1）：投影要能从账本重算出来。

段关着时账本不建投影（只删）；开段时已有的记忆、或「关→开→关→开」之间记下的，投影里都没有。所以段生效时
每次启动给每位主人排一次重建（第 n 位延后 n×7 秒，与向量回填错开），每日对账也重建一遍。重建按页翻在用的
断言（每页、每个隔间一个事务），逐条按「想要的边」与现有的边做差（幂等：已对的不动、不重发事件），再把
单值谓词的各组重算一遍矛盾。
"""

from __future__ import annotations

from collections import defaultdict
from typing import TYPE_CHECKING

from server.contexts.memory.adapters.documents import ASSERTIONS
from server.contexts.memory.domain.model import AssertionRecord, assertion_from
from server.contexts.memory.domain.predicates import is_single_valued
from server.contexts.memory.domain.relations import compartment_key
from server.kernel.scope import Scope

if TYPE_CHECKING:
    from datetime import timedelta

    from server.contexts.memory.application import Clock, Provider
    from server.contexts.memory.application.projection import MapProjection
    from server.kernel.storage.ports import Storage
    from server.kernel.workflow.ports import Scheduler

__all__ = ["REBUILD_TOPIC", "MapRebuild"]

REBUILD_TOPIC = "memory.map_rebuild"
PAGE = 500


class MapRebuild:
    """按账本重建一位主人的关系与矛盾投影。"""

    def __init__(self, *, storage: Provider[Storage], projection: MapProjection,
                 scheduler: Provider[Scheduler], clock: Clock) -> None:
        """注入存储、投影钩子、定时器与时钟。"""
        self._storage = storage
        self._projection = projection
        self._scheduler = scheduler
        self._clock = clock

    async def schedule(self, scope: Scope, *, delay: timedelta) -> None:
        """``delay`` 之后重建一次（同一个键：改期）。"""
        await self._scheduler().schedule(scope, key=REBUILD_TOPIC, at=self._clock() + delay,
                                         topic=REBUILD_TOPIC, payload={})

    async def run(self, scope: Scope) -> int:
        """重建；交回过了几条在用断言。"""
        storage = self._storage()
        groups: set[tuple[str, str, str]] = set()
        scopes: dict[str, Scope] = {}
        done = 0
        after: str | None = None
        while True:
            page = await storage.documents.query(scope, ASSERTIONS, where={"state": "active"},
                                                 limit=PAGE, after=after)
            by_room: dict[str, list[AssertionRecord]] = defaultdict(list)
            for doc in page.items:
                rec = assertion_from(doc.id, doc.body, doc.label)
                room = compartment_key(rec.current.label.compartment)
                scopes.setdefault(room, Scope(scope.owner_id, rec.current.label.compartment,
                                              scope.actor))
                by_room[room].append(rec)
                if is_single_valued(rec.current.predicate):
                    groups.add((room, rec.current.subject_id, rec.current.predicate))
            for room, rows in by_room.items():
                async with storage.unit_of_work(scopes[room]) as uow:
                    for rec in rows:
                        await self._projection.resync(uow, scopes[room], rec)
            done += len(page.items)
            if page.next_after is None:
                break
            after = page.next_after
        for room, subject_id, predicate in sorted(groups):
            async with storage.unit_of_work(scopes[room]) as uow:
                await self._projection.contradictions.recheck(uow, scopes[room], subject_id,
                                                              predicate)
        return done
