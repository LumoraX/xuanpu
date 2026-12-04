"""久不回测试的共用小件：上海时区、静默 22:00–08:00、时刻构造与能等的请求。"""

from __future__ import annotations

from dataclasses import replace
from datetime import UTC, datetime, time
from typing import Any
from zoneinfo import ZoneInfo

from server.contexts.governance.silence.domain.plan import QuietHours
from server.kernel.gate.ports import Counterparty, EffectClass, GateFacts, GateRequest, Origin
from server.kernel.scope import OWNER_LABEL, Actor
from tests.fakes.scope import scope_for

SHANGHAI = ZoneInfo("Asia/Shanghai")
QUIET = QuietHours(SHANGHAI, time(22, 0), time(8, 0))
BUTLER = scope_for("own_a", Actor("butler", "butler"))
FACTS = GateFacts(counterparty=(Counterparty("fake.contact:1", "老周"),),
                  content=("方案正在收尾，周五前发您",), channel="mail", draft_ref="drf_1")


def sh(day: int, hour: int, minute: int = 0) -> datetime:
    """上海 2026-12 某日某时（UTC 表示）。"""
    return datetime(2026, 12, day, hour, minute, tzinfo=SHANGHAI).astimezone(UTC)


NOW = sh(8, 15)
"""设计稿第 6.1 节的起点：上海 2026-12-08 15:00。"""


def wait_request(*, deadline: datetime | None = None, **kw: Any) -> GateRequest:
    """能等的请求：管家拟的、没染外来、发邮件给老周、到时「做」。"""
    request = GateRequest(scope=BUTLER, effect=EffectClass.OUTWARD, action="outbound.send_mail",
                          target="fake.contact:1", input_labels=(OWNER_LABEL,),
                          origin=Origin.BUTLER_DRAFTED, summary="给老周回邮件", change="create",
                          facts=replace(FACTS, deadline=deadline), on_silence="do")
    return replace(request, **kw)
