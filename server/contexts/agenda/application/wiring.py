"""把事务的命令、查询与到点处理接起来：组合模块与测试都从这里取。"""

from __future__ import annotations

from typing import TYPE_CHECKING

from server.contexts.agenda.application import (
    commitment_commands,
    event_commands,
    invitation_commands,
    matter_commands,
    reminder_commands,
    sync_commands,
    todo_commands,
)
from server.contexts.agenda.application.restore import restore_spec
from server.contexts.agenda.application.timers import TimerRouter

if TYPE_CHECKING:
    from server.contexts.agenda.application.ports import PortsFn
    from server.contexts.agenda.application.restore import Restorer
    from server.kernel.commands import CommandSpec

TIMER_HANDLER = "agenda.timers"
"""到点处理器在事件登记处的名字。"""


def restorers() -> dict[str, Restorer]:
    """各种条目的恢复函数（``agenda.restore_item`` 按种类分派）。"""
    return {"todo": todo_commands.restore_todo, "event": event_commands.restore_event,
            "invitation": invitation_commands.restore_invitation,
            "reminder": reminder_commands.restore_reminder,
            "matter": matter_commands.restore_matter,
            "commitment": commitment_commands.restore_commitment}


def timer_router(ports: PortsFn) -> TimerRouter:
    """事务的到点处理器：提醒、承诺、同步重试。"""
    return TimerRouter(ports, {
        reminder_commands.REMINDER_TOPIC: reminder_commands.on_reminder_timer,
        commitment_commands.COMMITMENT_TOPIC: commitment_commands.on_commitment_timer})


def command_specs(ports: PortsFn) -> list[CommandSpec]:
    """事务的全部命令。"""
    return [*todo_commands.specs(ports), *event_commands.specs(ports),
            *invitation_commands.specs(ports), sync_commands.spec(ports),
            *reminder_commands.specs(ports), *matter_commands.specs(ports),
            *commitment_commands.specs(ports), restore_spec(ports, restorers())]


__all__ = ["TIMER_HANDLER", "command_specs", "restorers", "timer_router"]
