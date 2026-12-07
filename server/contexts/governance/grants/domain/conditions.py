"""授权条件与对象规则的判定（设计稿第 5.3 节）：纯函数，输入是已取好的事实。

- ``no_conflict``：窗口里有任何忙的、不是被回应那条的日程与它重叠就不成立；
- ``working_hours``：按主人当前时区，窗口起止落在同一天、该天在 weekdays 里、时刻在 [start, end]；
- ``max_per_week``：本周（主人时区周一 0 点起）用到的次数 < n；
- ``relation`` 对象规则：对方是记忆实体（``ent_``），与主人（``ent_self``）一跳直连这条关系，
  出处是主人说的或已核实，标签可信——外来内容里自称「团队成员」的不算。

窗口为空时 ``no_conflict``、``working_hours`` 一律不成立。
"""

from __future__ import annotations

from datetime import datetime, time, timedelta, tzinfo
from typing import TYPE_CHECKING

from server.contexts.governance.grants.domain.model import parse_weekdays

if TYPE_CHECKING:
    from collections.abc import Iterable, Mapping

    from server.contexts.governance.api import CounterpartyRule

SELF_ENTITY = "ent_self"
"""记忆里代表主人自己的实体 id（与记忆上下文的约定相同；这里不 import 记忆的领域层）。"""
SOUND_PROVENANCE = frozenset({"owner_said", "verified"})
"""关系断言的出处只认主人说的与已核实的。"""
TRUSTED = frozenset({"owner", "verified"})
"""关系的标签只认可信的。"""

Window = tuple[datetime, datetime]


def in_working_hours(params: Mapping[str, str], window: Window | None, tz: tzinfo) -> bool:
    """窗口起止（主人时区）落在同一天、该天是工作日、时刻都在 ``[start, end]`` 里。"""
    if window is None:
        return False
    start, end = time.fromisoformat(params["start"]), time.fromisoformat(params["end"])
    days = parse_weekdays(params["weekdays"])
    first, last = (t.astimezone(tz) for t in window)
    if first.date() != last.date() or first.isoweekday() not in days:
        return False
    return start <= first.time() <= end and start <= last.time() <= end


def week_start(now: datetime, tz: tzinfo) -> datetime:
    """主人时区本周一 00:00（带时区）。"""
    local = now.astimezone(tz)
    monday = local.date() - timedelta(days=local.weekday())
    return datetime.combine(monday, time(0), tzinfo=tz)


def busy_overlap(events: Iterable[tuple[str, datetime, datetime, bool]], window: Window | None,
                 answers: str | None) -> bool:
    """``(id, 起, 止, 忙不忙)`` 里有没有与窗口重叠的忙日程（被回应的那条与空闲的不算）。

    没有窗口时交回 ``True``（当作「判不了」，``no_conflict`` 不成立）。
    """
    if window is None:
        return True
    start, end = window
    return any(busy and event_id != answers and ev_start < end and ev_end > start
               for event_id, ev_start, ev_end, busy in events)


def relation_holds(relations: Iterable[tuple[str, str, str, str, str, int]], *,
                   counterparty_id: str, predicate: str) -> bool:
    """记忆里对方与主人之间有没有可信的这条一跳关系。

    ``relations`` 是 ``(subject_id, predicate, object_id, provenance, label_trust, hops)``；
    两个方向都认（主人→对方、对方→主人）。
    """
    ends = {counterparty_id, SELF_ENTITY}
    return any(pred == predicate and hops == 1 and {subj, obj} == ends
               and prov in SOUND_PROVENANCE and trust in TRUSTED
               for subj, pred, obj, prov, trust, hops in relations)


def contact_matches(rule: CounterpartyRule, counterparty_id: str) -> bool:
    """``contact`` 规则：对方的 ``contact_id`` 全等。"""
    return rule.kind == "contact" and rule.ref == counterparty_id


def peer_matches(rule: CounterpartyRule, counterparty_id: str) -> bool:
    """``peer`` 规则（第三版）：对方对等方 id 全等。"""
    return rule.kind == "peer" and rule.ref == counterparty_id


def relation_applies(rule: CounterpartyRule, counterparty_id: str) -> bool:
    """``relation`` 规则只对记忆实体（``ent_`` 开头、不是主人自己）去查。"""
    return (rule.kind == "relation" and counterparty_id.startswith("ent_")
            and counterparty_id != SELF_ENTITY)


__all__ = ["SELF_ENTITY", "SOUND_PROVENANCE", "TRUSTED", "Window", "busy_overlap",
           "contact_matches", "in_working_hours", "peer_matches", "relation_applies",
           "relation_holds", "week_start"]
