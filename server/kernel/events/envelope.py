"""事件信封与事件登记端口。

事件在 ``UnitOfWork`` 里登记，与文档改动同一个事务提交；``seq`` 在提交时按主人分配，
每位主人从 1 起连续递增，回滚不占号。
"""

from __future__ import annotations

import re
from dataclasses import dataclass
from typing import TYPE_CHECKING, Any, Protocol

if TYPE_CHECKING:
    from collections.abc import Mapping
    from datetime import datetime

    from server.kernel.scope import Actor, Label, OwnerId

EVENT_TYPE_PATTERN = re.compile(r"^[a-z][a-z0-9_]*\.[A-Z][A-Za-z0-9]*$")
"""事件名的形状：``<上下文>.<事件名>``，上下文小写蛇形，事件名大驼峰。"""


@dataclass(frozen=True)
class EventEnvelope:
    """一条已提交的事件。"""

    event_id: str
    owner_id: OwnerId
    seq: int
    type: str
    actor: Actor
    label: Label
    at: datetime
    commission_id: str | None
    causation_id: str | None
    payload: dict[str, Any]


class EventAppender(Protocol):
    """在事务里登记事件；提交时分配 seq 并落库。"""

    def append(self, type: str, payload: Mapping[str, Any], *, label: Label,
               commission_id: str | None = None, causation_id: str | None = None) -> None:
        """登记一条事件。"""
        ...


def check_event_type(type: str) -> None:
    """校验事件名形如 ``<上下文>.<事件名>``，不合就抛 ``ValueError``。

    只管名字的形状；payload 按登记的模型校验见 ``server.kernel.events.registry``。
    """
    if not EVENT_TYPE_PATTERN.fullmatch(type):
        raise ValueError(
            f"事件名 {type!r} 不合规：应形如 '<上下文>.<事件名>'，如 'agenda.TodoCreated'"
        )
