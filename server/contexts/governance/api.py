"""治理上下文的公开协议与值类型（规范第 7.7 节）：等主人定的事、留痕、撤回。"""

from __future__ import annotations

from dataclasses import dataclass
from typing import TYPE_CHECKING, Protocol

if TYPE_CHECKING:
    from datetime import datetime

    from server.kernel.commands import CommandResult
    from server.kernel.scope import Actor, Scope


@dataclass(frozen=True)
class PendingDecision:
    """一件停在门前等主人定的事。"""

    decision_id: str
    summary: str
    created_at: datetime
    commission_id: str | None


@dataclass(frozen=True)
class Record:
    """一条留痕。"""

    id: str
    at: datetime
    actor: Actor
    action: str
    summary: str
    undo_id: str | None
    # 以下是加法（默认 None，追加在末尾以免破坏位置构造）：过闸留痕行才有值
    effect: str | None = None
    target: str | None = None
    origin: str | None = None
    outcome: str | None = None
    decision_id: str | None = None
    verdict: str | None = None
    """过闸那一刻的判定（``allow``、``confirm``、``deny``）；第 2 波 I1 加法：留痕里看得出哪次被拒。"""


class GovernanceApi(Protocol):
    """治理的公开入口。"""

    async def pending_decisions(self, scope: Scope) -> list[PendingDecision]:
        """等主人定的事。"""
        ...

    async def records(self, scope: Scope, *, after: str | None = None,
                      limit: int = 50) -> list[Record]:
        """新的在前（按 ``at``、``id`` 倒序）列留痕；``after`` 是上一页最后一条的 id，不认识抛 NotFoundError。"""
        ...

    async def undo(self, scope: Scope, undo_id: str) -> CommandResult:
        """撤回一件做过的事，交回反向命令的结果（与 ``UndoRegistry.undo`` 一样）；
        不认识的 ``undo_id`` 抛 ``NotFoundError``。"""
        ...
