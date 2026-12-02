"""通知的纯判定与当地时间：是否主动、按设计稿 5.2 表分流、下一个当地时刻。"""

from __future__ import annotations

from datetime import UTC, datetime, time

import pytest

from server.kernel.notify.policy import OWNER_COMMISSIONED, Route, is_proactive, route
from server.kernel.notify.ports import Notification, NotifySettings
from server.kernel.notify.wallclock import local_now, next_local

S = NotifySettings(time(8), time(22), time(8), 3)
"""默认设置：晨报 08:00，静默 22:00–08:00，每天 3 次。"""


def _n(kind: str, *, ref: str | None = None, proactive: bool = False,
       urgency: str = "interrupt") -> Notification:
    """造一条通知。"""
    assert urgency in ("interrupt", "digest")
    return Notification(kind=kind, urgency=urgency,  # type: ignore[arg-type]
                        title="t", body="b", ref=ref, proactive=proactive)


@pytest.mark.parametrize(("kind", "ref", "proactive", "expected"), [
    ("reminder", "r", False, False),
    ("reminder", None, False, True),
    ("concern", "x", False, True),
    ("result", "c", True, True),
    ("brief", None, False, True),
])
def test_is_proactive_table(kind: str, ref: str | None, proactive: bool,
                            expected: bool) -> None:
    """只有四种主人交代的、带 ref、且没标主动的，才不算主动。"""
    assert is_proactive(_n(kind, ref=ref, proactive=proactive)) is expected


def test_owner_commissioned_kinds() -> None:
    """豁免的种类恰好是四种。"""
    assert frozenset({"result", "decision", "follow_up", "reminder"}) == OWNER_COMMISSIONED


@pytest.mark.parametrize(("n", "settings", "local", "used", "expected"), [
    # 晨报：不论时段与名额都送达、不计数、离页立即投递
    (_n("brief"), S, time(23, 30), 3, Route("delivered", "", False, "now")),
    # digest：攒着
    (_n("concern", urgency="digest"), S, time(10), 0, Route("deferred", "digest", False, "none")),
    # 主动 interrupt：静默推迟
    (_n("concern"), S, time(23), 0, Route("deferred", "quiet_hours", False, "none")),
    # 主动 interrupt：今天满了
    (_n("concern"), S, time(10), 3, Route("deferred", "daily_limit", False, "none")),
    # 先判静默、再判每日上限
    (_n("concern"), S, time(23), 3, Route("deferred", "quiet_hours", False, "none")),
    # 主动 interrupt：送达并计数
    (_n("concern"), S, time(10), 0, Route("delivered", "", True, "now")),
    # 豁免 reminder：静默时段也照送
    (_n("reminder", ref="r"), S, time(23), 0, Route("delivered", "", False, "now")),
    # 豁免其余三种、静默时段内：邮件推迟到静默结束
    (_n("decision", ref="d"), S, time(23), 0, Route("delivered", "", False, "quiet_end")),
    # 豁免其余：照送
    (_n("result", ref="c"), S, time(10), 3, Route("delivered", "", False, "now")),
    # daily_limit=0：主动的一律攒着
    (_n("concern"), NotifySettings(time(8), time(22), time(8), 0), time(10), 0,
     Route("deferred", "daily_limit", False, "none")),
])
def test_route_rows(n: Notification, settings: NotifySettings, local: time, used: int,
                    expected: Route) -> None:
    """逐行对设计稿 5.2 表，自上而下先命中的为准。"""
    assert route(n, proactive=is_proactive(n), settings=settings, local=local,
                 used_today=used) == expected


def test_digest_exempt_is_deferred() -> None:
    """豁免的 digest 也攒着（digest 行在豁免行之前）。"""
    n = _n("result", ref="c", urgency="digest")
    assert route(n, proactive=False, settings=S, local=time(10), used_today=0) == Route(
        "deferred", "digest", False, "none")


def test_local_now_has_zone() -> None:
    """当地此刻带 ZoneInfo，墙上时间按时区换算。"""
    local = local_now(datetime(2026, 12, 1, 15, tzinfo=UTC), "Asia/Shanghai")
    assert local.hour == 23
    assert str(local.tzinfo) == "Asia/Shanghai"


def test_local_now_rejects_naive() -> None:
    """不带时区的 now 直接报错，不猜。"""
    with pytest.raises(ValueError):
        local_now(datetime(2026, 12, 1, 15), "Asia/Shanghai")


def test_next_local_basic() -> None:
    """上海当地 23:00 求 08:00 是次日；当地 07:00 求 08:00 是同一天。"""
    late = datetime(2026, 12, 1, 15, tzinfo=UTC)
    assert next_local(late, "Asia/Shanghai", time(8)) == datetime(2026, 12, 2, 0, tzinfo=UTC)
    early = datetime(2026, 12, 1, 23, tzinfo=UTC)  # 当地 12-02 07:00
    assert next_local(early, "Asia/Shanghai", time(8)) == datetime(2026, 12, 2, 0, tzinfo=UTC)


def test_next_local_strictly_later() -> None:
    """正好在那个时刻时取下一天的。"""
    at_eight = datetime(2026, 12, 2, 0, tzinfo=UTC)  # 当地 08:00
    assert next_local(at_eight, "Asia/Shanghai", time(8)) == datetime(
        2026, 12, 3, 0, tzinfo=UTC)


def test_next_local_returns_utc() -> None:
    """返回值是 UTC。"""
    result = next_local(datetime(2026, 12, 1, 15, tzinfo=UTC), "Asia/Shanghai", time(8))
    assert result.tzinfo is UTC


def test_next_local_across_dst() -> None:
    """纽约 2026-03-08 凌晨换夏令时：当地 01:00 EST 求 08:00 → 12:00 UTC（EDT）。"""
    now = datetime(2026, 3, 8, 6, tzinfo=UTC)
    assert next_local(now, "America/New_York", time(8)) == datetime(2026, 3, 8, 12, tzinfo=UTC)


def test_next_local_nonexistent_wall_time() -> None:
    """跳过的当地时刻（02:30 不存在）按墙上时钟往后挪，仍严格晚于 now。"""
    now = datetime(2026, 3, 8, 6, tzinfo=UTC)  # 当地 01:00 EST
    result = next_local(now, "America/New_York", time(2, 30))
    assert result > now
    assert result == datetime(2026, 3, 8, 7, 30, tzinfo=UTC)  # 03:30 EDT
