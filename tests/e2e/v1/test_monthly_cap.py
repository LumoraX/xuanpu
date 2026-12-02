"""场景五：月上限快用完 → 晨报这次不出、记下 ``skipped_budget``，主人交代的事照办。

对应 L8 验收 9、L10 第 5.4 节。

钟先拨到下个月 2 号当地 9:00（晨报与用量的自然月落在同一个月里，不受跑测试那天影响）→ 注册、
记一条 6 号到期的待办（晨报本来有话可说）→ 说一句话，模型调用经 L10 的真网关计量 → 按本月已用的
token 设上限，使已用落在提醒比例与上限之间（``near_cap``）→ 钟拨到 6 号当地 8:00 过一点（头几天的
三天已过，之后主人的话记 ``owner_task`` 而不是 ``onboarding``），持久定时器触发排着的
``steward.brief``（这几天服务像是睡着了，定时到点只触发一次，晨报按当地日期记在 6 号）：
``UsageBudget.admit(PROACTIVE)`` 不放行，晨报文档记 ``skipped_budget``，对话里没有晨报、
通知里没有 ``brief``、模型没收到晨报的调用 → 主人再说一句，照样回复，记在 ``owner_task`` 名下。
"""

from __future__ import annotations

import math
from datetime import datetime, timedelta
from typing import TYPE_CHECKING, Any
from zoneinfo import ZoneInfo

from tests.e2e.v1._model import Turn
from tests.e2e.v1.conftest import TIMEZONE, wait_for

if TYPE_CHECKING:
    from tests.e2e.v1.conftest import V1World

ZONE = ZoneInfo(TIMEZONE)
NEAR_RATIO = 0.8


def _next_month(day: int, hour: int) -> datetime:
    """主人时区里下个月某天的某个整点。"""
    today = datetime.now(ZONE).date()
    first = (today.replace(day=1) + timedelta(days=32)).replace(day=1)
    return datetime(first.year, first.month, day, hour, tzinfo=ZONE)


async def _set_near_cap(world: V1World) -> dict[str, Any]:
    """按本月已用的 token 设上限，让已用落在提醒比例与上限之间；交回设后的用量。"""
    spent = (await world.get("/v2/usage"))["totals"]
    used = int(spent["input_tokens"]) + int(spent["output_tokens"])
    assert used > 0, spent
    cap = math.ceil(used / 0.9)  # 已用约九成：过了八成的提醒线，没到上限
    resp = await world.http.put("/v2/usage/cap", json={
        "amount": cap, "unit": "tokens", "near_ratio": NEAR_RATIO})
    assert resp.status_code == 200, resp.text
    usage: dict[str, Any] = await world.get("/v2/usage")
    assert usage["state"] == "near_cap", usage
    return usage


async def test_near_cap_skips_brief_keeps_owner_task(v1_world: V1World) -> None:
    """快到上限：晨报跳过并记下，主人交代的事照办。"""
    world = v1_world
    world.clock.advance_to(_next_month(2, 9))
    morning = _next_month(6, 8)
    await world.signup()
    await world.command("agenda.create_todo", {
        "title": "交季度报表", "due": (morning + timedelta(hours=10)).isoformat()})
    world.model.script(Turn(reply="好的，记下了。"))
    await world.final_reply(await world.say("这周把季度报表交了"))
    usage = await _set_near_cap(world)
    proactive_before = usage["by_purpose"]["proactive"]["calls"]
    calls_before = len(world.model.requests)
    messages_before = [m["id"] for m in await world.messages()]

    # 钟拨到 6 号当地 8:00 过一点：持久定时器触发晨报
    world.clock.advance_to(morning + timedelta(seconds=30))
    brief_id = morning.date().isoformat()
    brief = await wait_for(lambda: world.stored("steward.brief", brief_id), timeout=10)
    assert brief["outcome"] == "skipped_budget", brief
    assert brief["budget_state"] == "near_cap", brief

    assert len(world.model.requests) == calls_before  # 晨报没调模型
    assert [m["id"] for m in await world.messages()] == messages_before  # 对话里没有晨报
    notes = await world.get("/v2/notifications")
    assert all(n["kind"] != "brief" for n in notes["items"]), notes
    assert (await world.get("/v2/usage"))["by_purpose"]["proactive"]["calls"] == \
        proactive_before

    # 主人交代的事照办：回复照来，调用记在 owner_task 名下
    owner_task_before = (await world.get("/v2/usage"))["by_purpose"]["owner_task"]["calls"]
    world.model.script(Turn(reply="好，明天上午提醒你。"))
    reply = await world.final_reply(await world.say("明天上午提醒我给财务打电话"))
    assert reply["text"].startswith("好，明天上午提醒你。"), reply["text"]
    after = await world.get("/v2/usage")
    assert after["by_purpose"]["owner_task"]["calls"] == owner_task_before + 2, after  # 领会、回复
    assert after["by_purpose"]["proactive"]["calls"] == proactive_before
