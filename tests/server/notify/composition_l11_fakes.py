"""测试用组合模块：除 L3 的五个端口与本线的两个端口外，全部接上假实现。

与 ``server.composition.events``、``server.composition.notify`` 一起组合，验证概览的「通知」块
在本线在场时可用。
"""

from __future__ import annotations

from typing import TYPE_CHECKING

from server.contexts.steward.commission.api import CommissionApi
from server.kernel.events.ports import EventHandlerRegistry, EventSubscriber, PresenceTracker
from server.kernel.notify.ports import Notifier, TransactionalMail
from server.kernel.workflow.ports import Scheduler
from tests.fakes.composition import wire

if TYPE_CHECKING:
    from server.composition import Composer


def compose(composer: Composer) -> None:
    """接上除 L3 五个端口、通知两个端口以外的全部假实现。"""
    wire(composer, without={EventSubscriber, EventHandlerRegistry, PresenceTracker, Scheduler,
                            CommissionApi, Notifier, TransactionalMail})
