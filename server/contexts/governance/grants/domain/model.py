"""长期授权的状态机与范围校验（设计稿第 5.2 节）：纯函数，输入都是已取好的事实。

范围校验 ``check_scope`` 是 ``propose`` 与 ``create`` 共用的七条规则（第 7 条「每位主人至多 100 条」
要数库，在服务里判）；任何一条不过抛 ``GrantInvalid``，消息以规则名开头（``actions：…``），
主人与调用方看得出是哪一条。
"""

from __future__ import annotations

import re
from dataclasses import dataclass, replace
from datetime import datetime, timedelta, tzinfo
from typing import TYPE_CHECKING, Literal

from server.contexts.governance.api import GrantCondition, GrantInvalid, GrantStateConflict

if TYPE_CHECKING:
    from collections.abc import Mapping

    from server.contexts.governance.api import GrantScope, GrantState

Operation = Literal["confirm", "revoke", "extend", "discard", "expire", "expire_proposal"]
"""能对一条授权做的状态迁移。"""

WINDOW_ACTIONS = frozenset({"outbound.respond_invite", "outbound.send_invite"})
"""带时间窗（占主人时间）的动作；``no_conflict``、``working_hours`` 只对它们判得了。"""

_HHMM = re.compile(r"^([01]\d|2[0-3]):[0-5]\d$")
_WEEKDAYS = re.compile(r"^[1-7](-[1-7]|(,[1-7])*)$")

# 每条迁移从哪些状态出发、到哪个状态（不合法的抛 GrantStateConflict）
_MOVES: dict[Operation, tuple[frozenset[str], str]] = {
    "confirm": (frozenset({"proposed"}), "active"),
    "revoke": (frozenset({"proposed", "active"}), "revoked"),
    "extend": (frozenset({"active", "expired"}), "active"),
    "discard": (frozenset({"proposed"}), "proposed"),
    "expire": (frozenset({"active"}), "expired"),
    "expire_proposal": (frozenset({"proposed"}), "expired"),
}


@dataclass(frozen=True)
class GrantLimits:
    """授权的上限与默认值（来自配置段 ``v2.grants``，构造时注入）。

    Attributes:
        default_days: 复述时没写到期，默认多少天。
        max_days: 到期最长离现在多少天（延期同样从延期那天算）。
        expiry_notice_days: 到期前多少天提醒主人。
        max_grants: 每位主人生效加待确认至多几条。
        proposal_days: 提议多少天没确认就作废。
        notice_min_days: 从生效到期满不足多少天的不提醒。
    """

    default_days: int = 90
    max_days: int = 365
    expiry_notice_days: int = 7
    max_grants: int = 100
    proposal_days: int = 7
    notice_min_days: int = 14


def move(state: GrantState, op: Operation) -> GrantState:
    """按状态机迁移一步，交回新状态；不合法抛 ``GrantStateConflict``。

    ``discard`` 只是检查（提议被删掉，状态不再有意义），交回原状态。
    """
    sources, target = _MOVES[op]
    if state not in sources:
        raise GrantStateConflict(f"授权现在是 {state}，不能 {op}")
    return target  # type: ignore[return-value]


def check_hhmm(text: str, *, field: str) -> None:
    """``HH:MM``（00:00–23:59）；不合抛 ``GrantInvalid``。"""
    if not _HHMM.match(text):
        raise GrantInvalid(f"{field}：时刻 {text!r} 要写成 HH:MM")


def parse_weekdays(text: str) -> frozenset[int]:
    """``"1-5"`` 或 ``"1,3,5"`` → 星期几的集合（周一为 1）；不合抛 ``GrantInvalid``。"""
    if not _WEEKDAYS.match(text):
        raise GrantInvalid(f"working_hours：weekdays {text!r} 要写成 1-5 或 1,3,5")
    if "-" in text:
        lo, hi = (int(x) for x in text.split("-"))
        if lo > hi:
            raise GrantInvalid(f"working_hours：weekdays {text!r} 起止颠倒")
        return frozenset(range(lo, hi + 1))
    return frozenset(int(x) for x in text.split(","))


def _check_condition(cond: GrantCondition) -> None:
    """一条条件的参数形状。"""
    params = dict(cond.params)
    if cond.kind == "working_hours":
        if set(params) != {"start", "end", "weekdays"}:
            raise GrantInvalid("working_hours：要且只要 start、end、weekdays")
        check_hhmm(params["start"], field="working_hours")
        check_hhmm(params["end"], field="working_hours")
        if params["start"] >= params["end"]:
            raise GrantInvalid("working_hours：start 要早于 end")
        parse_weekdays(params["weekdays"])
    elif cond.kind == "max_per_week":
        n = params.get("n", "")
        if set(params) != {"n"} or not n.isdigit() or not 1 <= int(n) <= 50:
            raise GrantInvalid("max_per_week：n 要是 1–50 的整数")
    elif cond.kind != "no_conflict":
        raise GrantInvalid(f"conditions：不认识的条件 {cond.kind!r}")
    elif params:
        raise GrantInvalid("no_conflict：不带参数")


def _check_actions(scope: GrantScope, catalog: Mapping[str, frozenset[str]]) -> None:
    """规则 1：动作非空、至多 6 个、不重复，都是 OC 命令且效应与授权一致。"""
    actions = scope.actions
    if not actions or len(actions) > 6 or len(set(actions)) != len(actions):
        raise GrantInvalid("actions：要 1–6 个不重复的命令")
    for name in actions:
        effects = catalog.get(name)
        if effects is None:
            raise GrantInvalid(f"actions：{name} 不是对外或承诺的命令，不能长期授权")
        if scope.effect not in effects:
            raise GrantInvalid(f"actions：{name} 的效应与授权的 {scope.effect} 不一致")


def _check_rules(scope: GrantScope, *, allow_peer: bool = False) -> None:
    """规则 2：对象规则 1–20 条；``relation`` 的谓词以 ``rel.`` 开头，``contact`` 有 id；
    ``peer`` 只在第三版放开。"""
    rules = scope.counterparty_rules
    if not 1 <= len(rules) <= 20:
        raise GrantInvalid("counterparty_rules：要 1–20 条")
    for rule in rules:
        if rule.kind == "peer" and not allow_peer:
            raise GrantInvalid("counterparty_rules：未开启第三版，不支持对另一个玄圃的授权（peer）")
        if not rule.ref.strip() or not rule.label.strip():
            raise GrantInvalid("counterparty_rules：每条要有对象与说法")
        if rule.kind == "relation" and not rule.ref.startswith("rel."):
            raise GrantInvalid(f"counterparty_rules：{rule.ref} 不是关系谓词（rel. 开头）")


def _check_conditions(scope: GrantScope) -> None:
    """规则 3：每种至多一条、参数合形状；时间窗条件只对带时间窗的动作。"""
    kinds = [c.kind for c in scope.conditions]
    if len(set(kinds)) != len(kinds):
        raise GrantInvalid("conditions：每种条件至多一条")
    for cond in scope.conditions:
        _check_condition(cond)
    windowed = {"no_conflict", "working_hours"} & set(kinds)
    if windowed and not set(scope.actions) <= WINDOW_ACTIONS:
        raise GrantInvalid("conditions：发邮件、发消息没有占的时间，判不了"
                           f"{'、'.join(sorted(windowed))}")


def _check_until(until: datetime, now: datetime, limits: GrantLimits) -> None:
    """规则 4：现在 < 到期 ≤ 现在加 ``max_days`` 天。"""
    if not now < until <= now + timedelta(days=limits.max_days):
        raise GrantInvalid(f"until：到期要晚于现在、不超过 {limits.max_days} 天")


def check_schedule_effect(scope: GrantScope) -> None:
    """规则 5 的前半：时间表只给全是对外的授权（到点办的是发送，不是替主人应承什么）。

    契约测试允许承诺类授权带时间表（``GrantsContract.test_schedule_once_requires_on``），所以这一条
    不在 ``GrantsApi`` 里判，由 ``grants.create``、``grants.propose`` 两条命令在调服务之前判。
    """
    if scope.schedule is not None and scope.effect != "outward":
        raise GrantInvalid("schedule：只有对外发送的授权能带时间表")


def _check_schedule(scope: GrantScope, tz: tzinfo) -> None:
    """规则 5 的后半：一次性的日期不晚于到期那天（主人本地日期）。"""
    schedule = scope.schedule
    if schedule is None:
        return
    if schedule.on is not None and schedule.on > scope.until.astimezone(tz).date():
        raise GrantInvalid("schedule：一次性的日期不能晚于授权到期那天")


def check_scope(scope: GrantScope, *, catalog: Mapping[str, frozenset[str]], now: datetime,
                tz: tzinfo, limits: GrantLimits, allow_peer: bool = False) -> None:
    """``propose`` 与 ``create`` 共用的范围校验（设计稿第 5.2 节第 1–5 条）。

    Args:
        scope: 待校验的范围。
        catalog: OC 命令名 → 它能被哪种授权效应覆盖（``outward``、``commitment``）。
        now: 现在。
        tz: 主人时区（一次性时间表比本地日期用）。
        limits: 上限。
        allow_peer: 是否允许 ``peer`` 对象规则（第三版生效时为真）。

    Raises:
        GrantInvalid: 任一条不过；消息以规则名开头。
    """
    _check_actions(scope, catalog)
    _check_rules(scope, allow_peer=allow_peer)
    _check_conditions(scope)
    _check_until(scope.until, now, limits)
    _check_schedule(scope, tz)


def check_extend(until: datetime, now: datetime, limits: GrantLimits) -> None:
    """延期的到期同样晚于现在、不超过现在加 ``max_days`` 天（从延期那天算）。"""
    _check_until(until, now, limits)


def with_schedule_cap(scope: GrantScope) -> GrantScope:
    """带时间表又没写次数上限的，自动补一条 ``max_per_week{n:1}``（免得被拿去办临时的事）。"""
    if scope.schedule is None or any(c.kind == "max_per_week" for c in scope.conditions):
        return scope
    cap = GrantCondition("max_per_week", {"n": "1"})
    return replace(scope, conditions=(*scope.conditions, cap))


def default_until(now: datetime, limits: GrantLimits) -> datetime:
    """复述时没写到期：现在加 ``default_days`` 天。"""
    return now + timedelta(days=limits.default_days)


__all__ = ["WINDOW_ACTIONS", "GrantLimits", "Operation", "check_extend", "check_hhmm",
           "check_schedule_effect", "check_scope", "default_until", "move", "parse_weekdays", "with_schedule_cap"]
