"""不含内容的本机匿名计数事件监听器。

订阅本主人事件流并只累加六个纯整数桶，绝不向 ``steward.anonymous_counts`` 写入任何自由文本、
对话词语或实体标识。按 ``envelope.id`` 在进程内做有界幂等去重，防止重复投递重复计数。
"""

from __future__ import annotations

from collections import deque
from typing import TYPE_CHECKING

from server.contexts.steward.application.acting import BUTLER
from server.kernel.scope import OwnerId, OwnerInactive

if TYPE_CHECKING:
    from collections.abc import Callable
    from datetime import datetime

    from server.contexts.steward.learning.adapters.documents import LearningDocuments
    from server.contexts.steward.learning.domain.counters import CounterBucket
    from server.kernel.events.envelope import EventEnvelope
    from server.kernel.scope import Scope, ScopeIssuer

ACTOR_ID = "steward.learning.counters"
"""事件处理器签发系统作用域用的执行者名。"""
HANDLER_NAME = "steward.learning.counters"
"""事件订阅处理器注册名。"""
_SEEN_LIMIT = 2048
"""内存事件去重窗口容量。"""


class CounterListener:
    """监听本主人事件流，累加不含内容的本机匿名改进计数。"""

    def __init__(
        self,
        docs: LearningDocuments,
        *,
        issuer: Callable[[], ScopeIssuer],
        clock: Callable[[], datetime],
    ) -> None:
        """注入学习文档存储、作用域签发器与时钟。"""
        self._docs = docs
        self._issuer = issuer
        self._clock = clock
        self._seen: set[str] = set()
        self._seen_order: deque[str] = deque()

    async def _scope_for(self, owner_id: str) -> Scope | None:
        """为主人签发管家作用域；主人停用或注销时跳过。"""
        try:
            system = await self._issuer().system(OwnerId(owner_id), actor_id=ACTOR_ID)
        except OwnerInactive:
            return None
        return system.as_actor(BUTLER)

    def _mark_seen(self, event_id: str) -> bool:
        """登记事件 id；若已处理过返回 ``False``。"""
        if event_id in self._seen:
            return False
        self._seen.add(event_id)
        self._seen_order.append(event_id)
        while len(self._seen_order) > _SEEN_LIMIT:
            oldest = self._seen_order.popleft()
            self._seen.discard(oldest)
        return True

    async def _bump(self, envelope: EventEnvelope, bucket: CounterBucket) -> None:
        """对事件所属主人累加指定纯整数桶。"""
        if not self._mark_seen(envelope.event_id):
            return
        scope = await self._scope_for(envelope.owner_id)
        if scope is None:
            return
        await self._docs.increment_count(scope, bucket, now=self._clock())

    async def on_correction_learned(self, envelope: EventEnvelope) -> None:
        """``steward.CorrectionLearned``：口头纠偏计数加 1。"""
        await self._bump(envelope, "corrections_made")

    async def on_undo_performed(self, envelope: EventEnvelope) -> None:
        """``governance.UndoPerformed``：成功撤回计数加 1。"""
        if envelope.payload.get("ok") is True:
            await self._bump(envelope, "undo_triggered")

    async def on_concern_dismissed(self, envelope: EventEnvelope) -> None:
        """``steward.ConcernDismissed``：被关掉/忽略的主动提醒计数加 1。"""
        await self._bump(envelope, "dismissed_reminders")

    async def on_pattern_spotted(self, envelope: EventEnvelope) -> None:
        """``steward.PatternSpotted``：发现重复交代模式计数加 1。"""
        await self._bump(envelope, "repeated_instructions")

    async def on_capability_approved(self, envelope: EventEnvelope) -> None:
        """``evolution.CapabilityApproved``：主人接受新本事提议计数加 1。"""
        await self._bump(envelope, "proposals_accepted")

    async def on_capability_rolled_back(self, envelope: EventEnvelope) -> None:
        """``evolution.CapabilityRolledBack``：主人退回新本事计数加 1。"""
        await self._bump(envelope, "proposals_rolled_back")


__all__ = ["ACTOR_ID", "HANDLER_NAME", "CounterListener"]
