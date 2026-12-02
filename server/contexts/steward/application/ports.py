"""管家应用层的端口：一轮对话的跑者、注意力预算、跟进来源。

``ConversationService`` 只经这些协议调后续任务的实现（Task 9 的 ``FollowUps`` 实现
``FollowUpSource``），本模块不 import 任何实现。
"""

from __future__ import annotations

from dataclasses import dataclass
from typing import TYPE_CHECKING, Protocol

from server.kernel.scope import OWNER_LABEL, Label

if TYPE_CHECKING:
    from collections.abc import Sequence
    from datetime import datetime

    from server.contexts.steward.domain.attention import Candidate, Selection
    from server.contexts.steward.domain.claims import ButlerReply
    from server.contexts.steward.domain.followups import FollowUp
    from server.contexts.steward.domain.messages import Card, Message
    from server.kernel.scope import Scope


@dataclass(frozen=True)
class TurnOutcome:
    """一轮对话办完的结果：回复、卡片、开出的委托、是否在问主人、回复的标签。"""

    reply: ButlerReply
    cards: tuple[Card, ...] = ()
    commission_ids: tuple[str, ...] = ()
    asks_owner: bool = False
    label: Label = OWNER_LABEL


class ButlerTurnRunner(Protocol):
    """跑一轮对话：读主人的一条话，办事，交回结果。"""

    async def run(self, scope: Scope, message: Message) -> TurnOutcome:
        """办这一轮；``scope`` 是主人本人的作用域，``message`` 是已存下的主人消息。"""
        ...


class AttentionBudget(Protocol):
    """注意力预算：从候选里挑出这次推给主人的几条。"""

    async def apply(self, scope: Scope, candidates: Sequence[Candidate], *,
                    now: datetime) -> Selection:
        """按打分、冷却与当日余量挑选。"""
        ...


class FollowUpSource(Protocol):
    """跟进来源：到点该催的事、催过之后的登记，以及「先放放」。"""

    async def due_candidates(self, scope: Scope, now: datetime) -> list[Candidate]:
        """到 ``now`` 为止该催的跟进，换成候选。"""
        ...

    async def mark_nudged(self, scope: Scope, ids: Sequence[str], now: datetime) -> None:
        """登记这些跟进在 ``now`` 催过了。"""
        ...

    async def park(self, scope: Scope, *, ref: str, reason: str, days: int,
                   label: Label = OWNER_LABEL) -> FollowUp:
        """先放放：``days`` 天后再提（规划工具 ``follow_up_later``）。"""
        ...
