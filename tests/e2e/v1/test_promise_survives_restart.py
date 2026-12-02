"""场景一：交代的事落到主人连的 Google、撞车有提醒、重启之后「在办」里还在（Review Focus 5）。

注册 → 连 Google（v2 连接流程，换令牌在 HTTP 层）→ 主人在 Google 日历里明早 8:30–9:00 已有一个会 →
说「明早九点跟老张对一下预算」→ 5 秒内拿到「在办」回执 → 待办与日程经 HTTP 落到 Google（按主人的
时区、带描述）→ 回复里提到撞车 → 在同一个数据目录上重启 → 概览的「在办」里还有这件事。
"""

from __future__ import annotations

import json
import time
from datetime import datetime, timedelta
from typing import TYPE_CHECKING, Any
from zoneinfo import ZoneInfo

from tests.e2e.v1._model import Turn

if TYPE_CHECKING:
    from tests.e2e.v1.conftest import V1World

ASK = "明早九点跟老张对一下预算"
TITLE = "跟老张对一下预算"
ACK_WINDOW = 0.5
"""这个场景把回执窗口缩到 0.5 秒（缺省 3 秒），不必真等模型 3 秒以上。"""
SLOW_MODEL = ACK_WINDOW + 1.5
"""领会那一次模型慢于回执窗口，接口先回「在办」。"""
ACK_LIMIT = 5.0
"""产品目标：收到话后 5 秒内有回执。"""


def _tomorrow(hour: int, minute: int = 0) -> datetime:
    """主人时区里明天的某个时刻。"""
    zone = ZoneInfo("Asia/Shanghai")
    day = datetime.now(zone).date() + timedelta(days=1)
    return datetime(day.year, day.month, day.day, hour, minute, tzinfo=zone)


def _created(world: V1World, path_part: str) -> list[dict[str, Any]]:
    """假 Google 收到的、路径含 ``path_part`` 的创建请求体。"""
    return [json.loads(r.content) for r in world.google.requests
            if r.method == "POST" and path_part in r.url.path]


async def test_promise_survives_restart(v1_world: V1World) -> None:
    """交代 → 在办回执 → Google 收到待办与日程 → 撞车提醒 → 重启后在办还在。"""
    world = v1_world
    world.ack_window = ACK_WINDOW
    await world.restart()
    await world.signup()
    await world.connect_google()
    nine = _tomorrow(9)
    world.google.put_event("owner@x.com", {
        "summary": "部门例会", "start": {"dateTime": _tomorrow(8, 30).isoformat()},
        "end": {"dateTime": nine.isoformat()}})
    world.model.script(Turn(
        intent={"is_commission": True, "goal": ASK, "people": ["老张"]},
        rounds=[[
            ("agenda__create_todo", {"title": TITLE, "description": ASK,
                                     "due": nine.isoformat()}),
            ("agenda__create_event", {"title": TITLE, "description": ASK,
                                      "start": nine.isoformat(),
                                      "end": (nine + timedelta(minutes=30)).isoformat(),
                                      "timezone": "Asia/Shanghai"}),
        ]],
        reply="好的，明早九点和老张对预算，待办和日程都记上了。", delay=SLOW_MODEL))

    started = time.monotonic()
    out = await world.say(ASK)
    acked = time.monotonic() - started
    # 回执不等模型：在模型办完之前就回来了，且在 5 秒之内
    assert acked < min(SLOW_MODEL, ACK_LIMIT), acked
    assert out["state"] == "working", out
    reply = await world.reply_after(out["reply"]["id"])
    # 撞车提醒（L8 验收 7）：点名 8:30 那个会，并给出挪法
    assert "8:30的「部门例会」挨得太紧" in reply["text"], reply["text"]
    assert "往后挪" in reply["text"]

    todos = _created(world, "/tasks/v1/lists/@default/tasks")
    events = _created(world, "/calendar/v3/calendars/primary/events")
    assert [t["title"] for t in todos] == [TITLE]
    assert ASK in str(todos[0].get("notes", ""))
    assert [e["summary"] for e in events] == [TITLE]
    assert events[0]["start"]["timeZone"] == "Asia/Shanghai"
    assert datetime.fromisoformat(events[0]["start"]["dateTime"]) == nine
    assert events[0]["description"] == ASK

    # 模型走的是 L10 的真网关：验证密钥的一次加这一轮的三次（领会、动手、回复）都记进了用量
    usage = await world.get("/v2/usage")
    assert usage["by_purpose"]["owner_task"]["calls"] == len(world.model.requests) == 4
    before = await world.get("/v2/overview")
    titles = [i["title"] for i in before["in_progress"]]
    assert ASK in titles, before

    await world.restart()
    after = await world.get("/v2/overview")
    assert [i["id"] for i in after["in_progress"]] == [i["id"] for i in before["in_progress"]]
    assert ASK in [i["title"] for i in after["in_progress"]]
