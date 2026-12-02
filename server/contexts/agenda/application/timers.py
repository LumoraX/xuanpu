"""到点处理：订阅 ``workflow.TimerFired``，按 topic 分给提醒、承诺与同步重试。

处理器拿到的只是信封；读写时用 ``ScopeIssuer.system(owner_id, actor_id="agenda.timers")``。
别的线的 topic 一律不管。
"""

from __future__ import annotations

from typing import TYPE_CHECKING, Any

from server.contexts.agenda.application.sync import SYNC_TOPIC, on_sync_timer

if TYPE_CHECKING:
    from collections.abc import Awaitable, Callable, Mapping

    from server.contexts.agenda.application.ports import AgendaPorts, PortsFn
    from server.kernel.events.envelope import EventEnvelope
    from server.kernel.scope import OwnerId

type Route = Callable[[AgendaPorts, OwnerId, Mapping[str, Any], float], Awaitable[None]]
"""一种到点的处理：（端口、主人、定时的原载荷、迟到秒数）。"""


async def _sync(ports: AgendaPorts, owner_id: OwnerId, payload: Mapping[str, Any],
                late_by_seconds: float) -> None:
    """同步重试到点。"""
    await on_sync_timer(ports, owner_id, payload)


class TimerRouter:
    """事务的到点处理器。"""

    def __init__(self, ports: PortsFn, routes: Mapping[str, Route] | None = None) -> None:
        """注入端口工厂与 topic → 处理的表（缺省只有同步重试，提醒与承诺由各自模块加上）。"""
        self._ports = ports
        self._routes: dict[str, Route] = {SYNC_TOPIC: _sync, **(routes or {})}

    async def handle(self, envelope: EventEnvelope) -> None:
        """按 topic 分派；不是事务的 topic 直接返回。"""
        route = self._routes.get(str(envelope.payload["topic"]))
        if route is None:
            return
        await route(self._ports(), envelope.owner_id, envelope.payload["payload"],
                    float(envelope.payload["late_by_seconds"]))


__all__ = ["Route", "TimerRouter"]
