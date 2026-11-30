"""委托超期跟进：预期完成的定时到点，就地发一次 ``CommissionOverdue``。"""

from __future__ import annotations

import logging
from datetime import datetime
from typing import TYPE_CHECKING

from server.contexts.steward.commission.application.service import (
    COLLECTION,
    EXPECT_TOPIC,
)
from server.contexts.steward.commission.domain.model import (
    decide_overdue,
    from_body,
    to_body,
)
from server.kernel.scope import OWNER_LABEL
from server.kernel.storage.ports import VersionConflict
from server.kernel.workflow.events import TimerFired

if TYPE_CHECKING:
    from collections.abc import Callable

    from server.kernel.events.envelope import EventEnvelope
    from server.kernel.scope import ScopeIssuer
    from server.kernel.storage.ports import Storage

logger = logging.getLogger(__name__)

OVERDUE_HANDLER = "steward.commission.overdue"
"""处理器名，也是系统执行者的 id。"""
_RETRIES = 5


class OverdueHandler:
    """处理 ``workflow.TimerFired``：只认 ``EXPECT_TOPIC``；陈旧的、已收口的、已发过的都不再发。"""

    def __init__(self, storage: Storage, issuer: ScopeIssuer, *,
                 now: Callable[[], datetime]) -> None:
        """依赖存储、作用域签发与注入的时钟。"""
        self._storage = storage
        self._issuer = issuer
        self._now = now

    async def __call__(self, envelope: EventEnvelope) -> None:
        """到点：读快照，``decide_overdue`` 有变化才在同一事务写快照并追加事件。"""
        fired = TimerFired.model_validate(envelope.payload)
        if fired.topic != EXPECT_TOPIC:
            return
        commission_id: str = fired.payload["commission_id"]
        revision: int = fired.payload["revision"]
        expect_by = datetime.fromisoformat(fired.payload["expect_by"])
        scope = await self._issuer.system(envelope.owner_id, actor_id=OVERDUE_HANDLER)
        for _ in range(_RETRIES):
            doc = await self._storage.documents.get(scope, COLLECTION, commission_id)
            if doc is None:
                logger.debug("超期定时到点时委托已不存在：%s", commission_id)
                return
            change = decide_overdue(from_body(doc.body), revision=revision,
                                    expect_by=expect_by, at=self._now())
            if change is None:
                return
            try:
                async with self._storage.unit_of_work(scope) as uow:
                    # 快照里记下 overdue_revision，重送也只发一次
                    await uow.documents.put(scope, COLLECTION, commission_id,
                                            to_body(change.record), label=OWNER_LABEL,
                                            expected_version=doc.version)
                    uow.events.append(change.type, change.payload, label=OWNER_LABEL,
                                      commission_id=commission_id)
            except VersionConflict:
                continue
            return
        raise VersionConflict(f"委托 {commission_id} 争用过多，超期提醒留待重送")
