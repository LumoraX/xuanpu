"""舞台映射表：事件类型 → 中英两份短句与「是否等主人」。

表是固定的，表外的类型、执行者不是管家或匠人的事件一律不上舞台（舞台不编造）。
"""

from __future__ import annotations

from dataclasses import dataclass
from typing import TYPE_CHECKING, Any, Literal

if TYPE_CHECKING:
    from collections.abc import Callable, Mapping

    from server.kernel.events.envelope import EventEnvelope

STAGE_ACTOR_KINDS = frozenset({"butler", "artisan"})
"""能上舞台的执行者种类。"""


@dataclass(frozen=True)
class StageRule:
    """一种事件的舞台写法。

    Attributes:
        action: 由 payload 得出（中文, 英文）两份短句。
        waiting: 由 payload 判断这件事是否停在门前等主人定。
    """

    action: Callable[[Mapping[str, Any]], tuple[str, str]]
    waiting: Callable[[Mapping[str, Any]], bool]


def _fixed(zh: str, en: str) -> Callable[[Mapping[str, Any]], tuple[str, str]]:
    """造一个不看 payload 的固定短句。"""
    return lambda _payload: (zh, en)


def _never(_payload: Mapping[str, Any]) -> bool:
    """不等主人。"""
    return False


def _always(_payload: Mapping[str, Any]) -> bool:
    """一定等主人。"""
    return True


_STEP_ACTIONS: Mapping[str, tuple[str, str]] = {
    "dispatched": ("派出去了", "Handed it off"),
    "progress": ("有了进展", "Made progress"),
    "accepted": ("验收了成果", "Checked the result"),
}


def _step_action(payload: Mapping[str, Any]) -> tuple[str, str]:
    """按步骤 kind 选短句；kind 不认得就让它抛 KeyError，不编造。"""
    return _STEP_ACTIONS[payload["kind"]]


STAGE_RULES: Mapping[str, StageRule] = {
    "steward.CommissionOpened": StageRule(_fixed("接下了一件委托", "Took on a commission"), _never),
    "steward.CommissionStepRecorded": StageRule(_step_action, _never),
    "steward.CommissionBlocked": StageRule(
        _fixed("卡住了，正在找办法", "Hit a blocker"), lambda p: bool(p["needs_owner"])),
    "steward.CommissionClosed": StageRule(_fixed("办完收口", "Wrapped it up"), _never),
    "steward.CommissionReopened": StageRule(_fixed("重新接着办", "Picked it back up"), _never),
    "workshop.JobStarted": StageRule(_fixed("开工", "Started work"), _never),
    "workshop.JobBlocked": StageRule(
        _fixed("卡住了", "Got stuck"), lambda p: bool(p.get("needs"))),
    "workshop.JobAccepted": StageRule(_fixed("交了成果", "Delivered"), _never),
    "workshop.JobFailed": StageRule(_fixed("没办成", "Couldn't finish"), _never),
    "workshop.JobCancelled": StageRule(_fixed("停下了", "Stopped"), _never),
    "governance.DecisionRequested": StageRule(
        _fixed("等你定", "Waiting for your call"), _always),
}


def stage_locale(locale: str) -> Literal["zh", "en"]:
    """主人的语言码取舞台语言：``zh*`` 用中文，其余用英文。"""
    return "zh" if locale.lower().startswith("zh") else "en"


def stage_event(envelope: EventEnvelope, *, locale: str) -> dict[str, Any] | None:
    """把一条事件映射成舞台事件；表外类型或执行者不是管家、匠人时返回 None。"""
    rule = STAGE_RULES.get(envelope.type)
    if rule is None or envelope.actor.kind not in STAGE_ACTOR_KINDS:
        return None
    zh, en = rule.action(envelope.payload)
    return {
        "actor": {"kind": envelope.actor.kind, "id": envelope.actor.id},
        "action": zh if stage_locale(locale) == "zh" else en,
        "commission_id": envelope.commission_id,
        "at": envelope.at.isoformat(),
        "event_ref": envelope.event_id,
        "waiting_for_owner": rule.waiting(envelope.payload),
    }
