"""L3 端到端：真组合根、真工作者，从推进委托一路走到事件流上看见超期提醒。

推进带 ``expect_by`` → 定时工作者到点投 ``workflow.TimerFired`` → 分发器工作者把它交给超期
处理器 → 处理器追加 ``steward.CommissionOverdue`` → 事件流订阅收到。全程用真时钟，等待有上限。
"""

from __future__ import annotations

import asyncio
import base64
from datetime import UTC, datetime, timedelta
from typing import cast

from server.composition import compose_all
from server.contexts.steward.commission.api import CommissionApi, CommissionStep
from server.kernel.config import ServerConfig
from server.kernel.events.ports import EventSubscriber
from tests.fakes.scope import scope_for

MODULES = ["tests.server.events.l3_fakes", "server.composition.events"]
KEY = base64.b64encode(b"k" * 32).decode()


def _config() -> ServerConfig:
    """第一版开着；定时与分发器的 tick 调短，端到端在一两秒内走完。"""
    return ServerConfig.model_validate({
        "data_dir": "/var/lib/xuanpu", "root_key_hash": "a" * 64,
        "master_keys": {"k1": KEY}, "primary_master_key": "k1",
        "v1": {"enabled": True, "test_auth": True,
               "events": {"scheduler_tick_seconds": 0.1}}})


async def _first_of(sub: EventSubscriber, type_: str) -> str | None:
    """订阅主人 A 的事件流，等到第一条 ``type_``，返回它的 commission_id。"""
    async for envelope in sub.subscribe(scope_for("own_a"), after_seq=0):
        if envelope.type == type_:
            return envelope.commission_id
    raise AssertionError("事件流提前结束")


async def test_expect_by_reaches_stream_as_overdue() -> None:
    """expect_by 一秒后到点：五秒内事件流上出现这件委托的 CommissionOverdue。"""
    composer = compose_all(_config(), modules=MODULES)
    scope = scope_for("own_a")
    async with composer.run():
        api = cast("CommissionApi", composer.port(CommissionApi))
        sub = cast("EventSubscriber", composer.port(EventSubscriber))
        waiter = asyncio.create_task(_first_of(sub, "steward.CommissionOverdue"))
        opened = await api.open(scope, "订机票", source_message_id="m1")
        expect_by = datetime.now(UTC) + timedelta(seconds=1)
        await api.advance(scope, opened.id, CommissionStep("dispatched", "派给匠人",
                                                           expect_by=expect_by))
        try:
            assert await asyncio.wait_for(waiter, 5) == opened.id
        finally:
            waiter.cancel()
            await asyncio.gather(waiter, return_exceptions=True)
