"""语义索引的事件处理器与启动回填（N5 设计稿 5.5）。

- ``workflow.TimerFired``：本线两个主题——建索引一轮、每日对账；
- 账本的断言与实体事件：提交之后，没有在排的建索引定时就排一个（标脏在事务里，排定时在事务外）；
- 启动后：给还没有索引状态的主人回填，第 n 位延后 ``n × 7`` 秒起排（错开，免得同时抢服务商限流）。
"""

from __future__ import annotations

import logging
from datetime import timedelta
from typing import TYPE_CHECKING

from server.contexts.memory.application.map_rebuild import REBUILD_TOPIC
from server.contexts.memory.application.semantic import owner_tag
from server.contexts.memory.application.vector_sweep import RECONCILE_TOPIC, SWEEP_TOPIC
from server.kernel.scope import OwnerInactive

if TYPE_CHECKING:
    from server.contexts.memory.application import Provider
    from server.contexts.memory.application.map_rebuild import MapRebuild
    from server.contexts.memory.application.vector_sweep import VectorSweep
    from server.kernel.events.envelope import EventEnvelope
    from server.kernel.scope import OwnerId, Scope, ScopeIssuer
    from server.kernel.storage.ports import Storage

logger = logging.getLogger(__name__)

__all__ = ["HANDLER", "SUBSCRIBED", "VectorHandlers", "backfill_all"]

HANDLER = "memory.vector_index"
"""处理器名，也是系统作用域的执行者 id。"""
SUBSCRIBED = (
    "workflow.TimerFired", "memory.AssertionRecorded", "memory.AssertionCorrected",
    "memory.AssertionVerified", "memory.AssertionRestored", "memory.AssertionRetracted",
    "memory.AssertionForgotten", "memory.EntityMerged", "memory.EntityUnmerged",
)
"""订阅的事件。"""
STAGGER = timedelta(seconds=7)


class VectorHandlers:
    """到点跑一轮或对账；账本变了就保证有一轮在排。"""

    def __init__(self, *, sweep: Provider[VectorSweep], rebuild: Provider[MapRebuild],
                 issuer: Provider[ScopeIssuer]) -> None:
        """注入建索引的工作、投影重建（延迟取）与作用域签发器。"""
        self._sweep = sweep
        self._rebuild = rebuild
        self._issuer = issuer

    async def _scope(self, owner_id: OwnerId) -> Scope:
        """这位主人的系统作用域。"""
        return await self._issuer().system(owner_id, actor_id=HANDLER)

    async def __call__(self, envelope: EventEnvelope) -> None:
        """按事件类型分派；别的定时主题不理。"""
        if envelope.type == "workflow.TimerFired":
            topic = envelope.payload.get("topic")
            if topic == SWEEP_TOPIC:
                await self._sweep().run(await self._scope(envelope.owner_id))
            elif topic == REBUILD_TOPIC:
                await self._rebuild().run(await self._scope(envelope.owner_id))
            elif topic == RECONCILE_TOPIC:
                scope = await self._scope(envelope.owner_id)
                await self._rebuild().run(scope)
                await self._sweep().reconcile(scope)
            return
        await self._sweep().nudge(await self._scope(envelope.owner_id))


async def backfill_all(storage: Provider[Storage], sweep: VectorSweep, rebuild: MapRebuild,
                       issuer: Provider[ScopeIssuer]) -> int:
    """每位主人排一次投影重建（段关着那些日子记下的要补上），没有索引状态的另起一次回填；交回回填了几位。"""
    n = 0
    i = 0
    async for owner_id in storage().owners():
        try:
            scope = await issuer().system(owner_id, actor_id=HANDLER)
        except OwnerInactive:
            logger.info("主人不在用，跳过回填：owner=%s", owner_tag(owner_id))
            continue
        await rebuild.schedule(scope, delay=STAGGER * i)
        i += 1
        if await sweep.backfill(scope, delay=STAGGER * n):
            n += 1
    return n
