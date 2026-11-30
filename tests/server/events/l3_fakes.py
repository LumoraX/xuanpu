"""L3 组合测试用的组合模块：其余端口接假实现，L3 自己的五个端口留给真组合模块。

不叫 ``test_*.py``：它是 ``compose_all(modules=...)`` 用的模块，不是测试。
"""

from __future__ import annotations

from typing import TYPE_CHECKING

from server.contexts.steward.commission.api import CommissionApi
from server.kernel.events.ports import EventHandlerRegistry, EventSubscriber, PresenceTracker
from server.kernel.workflow.ports import Scheduler
from tests.fakes.composition import wire

if TYPE_CHECKING:
    from server.composition import Composer


def compose(composer: Composer) -> None:
    """接上除 L3 五个端口以外的全部假实现。"""
    wire(composer, without={EventSubscriber, EventHandlerRegistry, PresenceTracker, Scheduler,
                            CommissionApi})
