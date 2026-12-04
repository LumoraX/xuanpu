"""定期授权到点的管家侧（设计稿第 5.6 节、契约稿第 11.4 节）：订阅 ``governance.GrantScheduleDue``。

到点：重读授权，仍生效才开一件委托（``source_message_id`` 是 ``run_key``，同一次到点只开一件），
再让管家在没有主人消息的一轮里办它（``ScheduledTurns.run``；不伪造主人消息，对外的一律管家拟的，
只能经 R11 或 R12）。模型不可用、本月用量到上限：发一条 ``result`` 通知说没办成，委托留着、不重试。
"""

from __future__ import annotations

import logging
from typing import TYPE_CHECKING

from server.contexts.governance.events import GrantScheduleDue
from server.kernel.models.ports import BudgetExceeded, ModelNotConfigured
from server.kernel.notify.ports import Notification

if TYPE_CHECKING:
    from collections.abc import Callable

    from server.contexts.governance.api import GrantsApi
    from server.contexts.steward.commission.api import CommissionApi
    from server.contexts.steward.extensions import ScheduledTurns
    from server.kernel.events.envelope import EventEnvelope
    from server.kernel.notify.ports import Notifier
    from server.kernel.scope import ScopeIssuer

logger = logging.getLogger(__name__)

HANDLER = "steward.grants"
"""处理器名，也是系统执行者的 id。"""


class GrantScheduleRunner:
    """把定期授权的一次到点变成一件委托，交给管家办。"""

    def __init__(self, *, grants: Callable[[], GrantsApi], commission: Callable[[], CommissionApi],
                 turns: Callable[[], ScheduledTurns], notifier: Callable[[], Notifier],
                 issuer: Callable[[], ScopeIssuer]) -> None:
        """注入授权、委托、到点的一轮、通知与作用域签发。"""
        self._grants = grants
        self._commission = commission
        self._turns = turns
        self._notifier = notifier
        self._issuer = issuer

    async def __call__(self, envelope: EventEnvelope) -> None:
        """处理一次到点；授权已不生效（收回、到期）就什么都不做。"""
        due = GrantScheduleDue.model_validate(envelope.payload)
        scope = await self._issuer().system(envelope.owner_id, actor_id=HANDLER)
        grant = await self._grants().get(scope, due.grant_id)
        if grant is None or grant.state != "active" or grant.scope.schedule is None:
            logger.debug("定期授权到点时已不生效：%s", due.grant_id)
            return
        brief = grant.scope.schedule.brief
        item = await self._commission().open(scope, brief, source_message_id=due.run_key)
        if item.state == "closed":
            logger.debug("定期授权这次到点已办完（委托已收口）：%s", due.run_key)
            return
        # 重投时再调是安全的：ScheduledTurns.run 按 source 记进度，办完的再调是空操作，
        # 办到一半的接着办（派过的命令按进度里的幂等键不重派）
        try:
            await self._turns().run(scope, commission_id=item.id, brief=brief,
                                    source=due.run_key, labels=(grant.label,))
        except (ModelNotConfigured, BudgetExceeded) as exc:
            why = "模型不可用" if isinstance(exc, ModelNotConfigured) else "本月用量到了上限"
            await self._notifier().notify(scope, Notification(
                kind="result", urgency="digest", title="到点的事没办成",
                body=f"到点的「{grant.summary}」没办成：{why}，要办在对话里跟我说一声",
                ref=item.id, proactive=False))


__all__ = ["HANDLER", "GrantScheduleRunner"]
