"""组合根里的长期授权（HTTP 与集成用例共用）：真闸门、真授权模块、N1 四条命令的同名假命令。

补齐模块会连命令总线一起补（建在假实现自己的闸门上），这里补齐时跳过命令总线，让组合根收尾时
自己造第二版总线、建在真闸门上——R11 问的才是本线的 ``GrantLookup``。
"""

from __future__ import annotations

from datetime import UTC, datetime
from typing import TYPE_CHECKING, Any

from server.composition import Composer, gate, grants, import_event_modules
from server.contexts.steward.extensions import ScheduledTurns
from server.kernel.clock import WallClock
from server.kernel.commands import CommandBus
from tests.fakes.composition import fake_ports
from tests.server.governance.grants.rig import fake_oc_specs
from tests.server.test_v2_wiring import config

if TYPE_CHECKING:
    from server.kernel.commands import CommandContext

NOW = datetime(2026, 12, 1, 2, 0, tzinfo=UTC)
"""上海周二 10:00。"""


class NoTurns:
    """用不到到点的一轮。"""

    async def run(self, scope: Any, *, commission_id: str, brief: str, source: str,
                  labels: Any) -> None:
        """不该被调。"""
        raise AssertionError("不该触发到点的一轮")


def composed(sent: list[CommandContext] | None = None, *, on: bool = True) -> Composer:
    """钉住时钟的组合根；``on`` 为假时授权段关着。"""
    cfg = config(v2=True, grants=on)
    composer = Composer(cfg.v1, server=cfg, v2=cfg.v2,
                        overrides={WallClock: lambda: NOW, ScheduledTurns: NoTurns()})
    import_event_modules()
    gate.compose(composer)
    grants.compose(composer)
    for spec in fake_oc_specs(sent):
        composer.register_command(spec)
    taken = set(composer.ports()) | composer.promised_ports()
    for port_type, impl in fake_ports(v2=True).items():
        if port_type not in taken and port_type is not CommandBus:
            composer.provide(port_type, impl)
    composer.finish()
    return composer
