"""委托的公开协议与值类型（规范第 7.7 节）：一件事从接到到收口。"""

from __future__ import annotations

from dataclasses import dataclass
from typing import TYPE_CHECKING, Literal, Protocol

if TYPE_CHECKING:
    from datetime import datetime

    from server.kernel.scope import Scope

CommissionState = Literal["opened", "dispatched", "accepted", "blocked", "closed"]


@dataclass(frozen=True)
class CommissionStep:
    """委托往前走的一步。"""

    kind: Literal["dispatched", "progress", "accepted"]
    summary: str
    ref: str | None = None
    expect_by: datetime | None = None


@dataclass(frozen=True)
class Blocker:
    """卡点：卡在哪、备选路径、需要主人补的最少信息；三项都不能为空。"""

    reason: str
    alternatives: tuple[str, ...]
    needs_from_owner: str

    def __post_init__(self) -> None:
        """三项都必须有内容。"""
        if not self.reason or not self.alternatives or not self.needs_from_owner:
            raise ValueError("卡点必须同时给出原因、备选路径与需要主人补的信息")


@dataclass(frozen=True)
class Commission:
    """一件委托。"""

    id: str
    brief: str
    state: CommissionState
    source_message_id: str
    opened_at: datetime
    updated_at: datetime
    last_step: CommissionStep | None
    blocker: Blocker | None
    outcome: str | None


class CommissionApi(Protocol):
    """委托的公开入口。

    状态转换（不合规则的一律抛 ``ConflictError``；没有这件委托抛 ``NotFoundError``）：

    | 动作 | 从 | 到 |
    | --- | --- | --- |
    | ``advance`` 步骤 ``dispatched`` | opened、blocked | dispatched |
    | ``advance`` 步骤 ``accepted`` | dispatched | accepted |
    | ``advance`` 步骤 ``progress`` | opened、dispatched、accepted 保持原状态；blocked | dispatched（并清掉卡点） |
    | ``block`` | opened、dispatched | blocked |
    | ``close`` | 任何未收口的状态 | closed |

    closed 是终态：对它的任何操作都抛 ``ConflictError``。
    """

    async def open(self, scope: Scope, brief: str, *, source_message_id: str) -> Commission:
        """接下一件委托。"""
        ...

    async def get(self, scope: Scope, commission_id: str) -> Commission | None:
        """取委托；没有返回 None。"""
        ...

    async def advance(self, scope: Scope, commission_id: str,
                      step: CommissionStep) -> Commission:
        """往前走一步。"""
        ...

    async def block(self, scope: Scope, commission_id: str, blocker: Blocker) -> Commission:
        """标记卡住。"""
        ...

    async def close(self, scope: Scope, commission_id: str, outcome: str) -> Commission:
        """收口。"""
        ...

    async def open_commissions(self, scope: Scope) -> list[Commission]:
        """还没收口的委托。"""
        ...


# 「需要主人补的信息」写成这些词，说明其实不需要主人出手。
NO_NEEDS: frozenset[str] = frozenset({"无", "无需", "不需要", "none", "n/a"})


def blocker_needs_owner(blocker: Blocker) -> bool:
    """卡点是否真的需要主人出手：``needs_from_owner`` 不是「无」之类的词。"""
    return blocker.needs_from_owner.strip().lower() not in NO_NEEDS
