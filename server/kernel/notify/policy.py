"""通知的纯判定：是否主动、一条通知怎么走（L11 设计稿第 5.2 节）。

这里没有 IO：当地时刻、今天已计的次数都由调用方算好传进来，便于逐行对表测试。
"""

from __future__ import annotations

from dataclasses import dataclass
from typing import TYPE_CHECKING, Literal

if TYPE_CHECKING:
    from datetime import time

    from server.kernel.notify.ports import Notification, NotifySettings

OWNER_COMMISSIONED = frozenset({"result", "decision", "follow_up", "reminder"})
"""可以不算主动的四种：交代过的事的回报、等主人定的事、对主人承诺的跟进、主人自己设的提醒。"""


@dataclass(frozen=True)
class Route:
    """一条通知的去向。

    Attributes:
        status: 页面内送达（亮起）还是推迟（攒着）。
        reason: 推迟的理由（``digest``、``quiet_hours``、``daily_limit``）；送达时为空串。
        counts: 是否占今天的主动名额。
        offpage: 页面关着时怎么送：``none`` 不送，``now`` 立即，``quiet_end`` 等静默结束。
    """

    status: Literal["delivered", "deferred"]
    reason: str
    counts: bool
    offpage: Literal["none", "now", "quiet_end"]


def is_proactive(n: Notification) -> bool:
    """按种类与 ``ref`` 判定是否主动，不信调用方的旗标（只会更严）。

    只有四种主人交代的、带 ``ref``、且调用方没标主动的，才不算主动；其余一律主动。
    """
    commissioned = n.kind in OWNER_COMMISSIONED and bool(n.ref) and not n.proactive
    return not commissioned


def route(n: Notification, *, proactive: bool, settings: NotifySettings, local: time,
          used_today: int) -> Route:
    """按设计稿 5.2 表自上而下取第一条命中的规则。

    先判静默、再判每日上限；晨报不受静默影响、不计数（月上限由调用方在此之前判）。
    """
    if n.kind == "brief":
        # 晨报的时刻是主人自己定的：到点照送，不占名额
        return Route("delivered", "", False, "now")
    if n.urgency == "digest":
        return Route("deferred", "digest", False, "none")
    quiet = settings.in_quiet_hours(local)
    if proactive:
        return _route_proactive(settings, quiet=quiet, used_today=used_today)
    if n.kind == "reminder" or not quiet:
        # 主人设在几点的提醒就该几点响，静默时段也送
        return Route("delivered", "", False, "now")
    return Route("delivered", "", False, "quiet_end")


def _route_proactive(settings: NotifySettings, *, quiet: bool, used_today: int) -> Route:
    """主动且要打断的：静默时段推迟，名额满了推迟，其余送达并计数。"""
    if quiet:
        return Route("deferred", "quiet_hours", False, "none")
    if used_today >= settings.daily_limit:
        return Route("deferred", "daily_limit", False, "none")
    return Route("delivered", "", True, "now")
