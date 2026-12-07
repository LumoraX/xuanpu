"""舞台映射表：事件类型 → 中英两份短句与「是否等主人」。

表是固定的，表外的类型、执行者不是管家或匠人的事件一律不上舞台（舞台不编造）。第 3 波新事件的
短句照 W3-0 契约稿第 10.2 节；第 4 波新事件的短句照 W4-0 契约稿第 9.2 节；第二、三版关着时
这些事件不会发生，表变长不影响既有版本。
payload 形状不对（步骤 kind 不在表里、缺 ``needs_owner`` 等）的那条也不上舞台：返回 None 并记一条
WARNING（只含事件类型、seq 与异常类名，不含内容），不让一条坏事件卡住舞台查询或事件流。
"""

from __future__ import annotations

import logging
from dataclasses import dataclass
from typing import TYPE_CHECKING, Any, Literal

from server.kernel.events.logsafe import log_error

if TYPE_CHECKING:
    from collections.abc import Callable, Mapping

    from server.kernel.events.envelope import EventEnvelope

logger = logging.getLogger(__name__)

STAGE_ACTOR_KINDS = frozenset({"butler", "artisan"})
"""能上舞台的执行者种类。"""


@dataclass(frozen=True)
class StageRule:
    """一种事件的舞台写法。

    Attributes:
        action: 由 payload 得出（中文, 英文）两份短句；返回 ``None`` 表示该载荷不上舞台。
        waiting: 由 payload 判断这件事是否停在门前等主人定。
    """

    action: Callable[[Mapping[str, Any]], tuple[str, str] | None]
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


def _settled_action(payload: Mapping[str, Any]) -> tuple[str, str]:
    """久不回的结论：按 ``act`` 选两句之一；``act`` 不是布尔就抛 ``TypeError``，不编造。"""
    act = payload["act"]
    if not isinstance(act, bool):
        raise TypeError("act 不是布尔")
    if act:
        return ("你没回，我按说好的办了", "You didn't reply, so I went ahead")
    return ("你没回，这件先不办", "You didn't reply, so I held off")


def _send_unknown(payload: Mapping[str, Any]) -> bool:
    """发送失败时结果不明（``outcome == "unknown"``）要主人看一眼。"""
    return bool(payload["outcome"] == "unknown")


_V2_RULES: Mapping[str, StageRule] = {
    # 第 3 波新事件（W3-0 契约稿第 10.2 节）；「不上舞台」的不进表
    "outbound.DraftCreated": StageRule(_fixed("拟了一份稿", "Drafted a message"), _never),
    "outbound.DraftEdited": StageRule(_fixed("改了拟稿", "Revised the draft"), _never),
    "outbound.Sent": StageRule(_fixed("发出去了", "Sent it"), _never),
    "outbound.SendFailed": StageRule(_fixed("没发出去", "Couldn't send"), _send_unknown),
    "outbound.InviteCancelled": StageRule(_fixed("撤回了邀请", "Withdrew the invite"), _never),
    "outbound.InvitationAnswered": StageRule(_fixed("回了邀请", "Answered an invite"), _never),
    "governance.GrantProposed": StageRule(
        _fixed("复述了一条长期授权", "Proposed a standing grant"), _always),
    "governance.GrantUsed": StageRule(
        _fixed("按长期授权办了", "Acted on a standing grant"), _never),
    "governance.SilenceReminded": StageRule(_fixed("提醒你还没回", "Reminded you"), _always),
    "governance.SilenceSettled": StageRule(_settled_action, _never),
    "governance.DecisionWithdrawn": StageRule(
        _fixed("收回了一件等你定的事", "Withdrew a pending item"), _never),
    "steward.InquiryOpened": StageRule(_fixed("去外面查证", "Went to check"), _never),
    "steward.InquiryProgressed": StageRule(_fixed("查到一些", "Found something"), _never),
    "steward.InquiryResolved": StageRule(_fixed("查证完了", "Finished checking"), _never),
    "memory.ContradictionFound": StageRule(
        _fixed("发现说法对不上", "Spotted a contradiction"), _never),
    "workshop.ConsultStarted": StageRule(_fixed("请几位匠人会诊", "Called a consult"), _never),
    "workshop.ConsultConcluded": StageRule(
        _fixed("会诊有了结论", "The consult concluded"), _never),
}


def _envelope_received_action(payload: Mapping[str, Any]) -> tuple[str, str] | None:
    """互联收信仅在收到组织交办（``assignment.dispatch``）时上舞台；缺或坏 ``topic`` 报错。"""
    topic = payload["topic"]
    if not isinstance(topic, str):
        raise TypeError("topic 不是字符串")
    if topic != "assignment.dispatch":
        return None
    return ("收到组织的交办", "Received an assignment from organization")


_V3_RULES: Mapping[str, StageRule] = {
    # 第 4 波新事件（W4-0 契约稿第 9.2 节）；「不上舞台」的不进表，STAGE_ACTOR_KINDS 不放宽（C28）
    "federation.EnvelopeReceived": StageRule(_envelope_received_action, _never),
    "organization.SeatHandedOver": StageRule(
        _fixed("席位换了负责方", "Handed over a seat"), _never),
    "organization.GoalSet": StageRule(
        _fixed("更新了组织目标", "Updated organization goals"), _never),
    "organization.GoalRetired": StageRule(
        _fixed("更新了组织目标", "Updated organization goals"), _never),
    "organization.AssignmentDispatched": StageRule(
        _fixed("派活到席位", "Dispatched to a seat"), _never),
    "organization.AssignmentAccepted": StageRule(
        _fixed("验收了席位成果", "Accepted seat deliverable"), _never),
    "governance.CrossCompartmentRequested": StageRule(
        _fixed("等你确认跨隔间使用", "Waiting for cross-compartment approval"), _always),
    "evolution.CapabilityProposed": StageRule(
        _fixed("提议了一项新本事", "Proposed a new capability"), _always),
    "steward.CorrectionLearned": StageRule(
        _fixed("记住了你的纠正", "Noted your correction"), _never),
}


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
    **_V2_RULES,
    **_V3_RULES,
}


def stage_locale(locale: str) -> Literal["zh", "en"]:
    """主人的语言码取舞台语言：``zh*`` 用中文，其余用英文。"""
    return "zh" if locale.lower().startswith("zh") else "en"


def stage_event(envelope: EventEnvelope, *, locale: str) -> dict[str, Any] | None:
    """把一条事件映射成舞台事件；表外类型、执行者不是管家或匠人、payload 形状不对时返回 None。"""
    rule = STAGE_RULES.get(envelope.type)
    if rule is None or envelope.actor.kind not in STAGE_ACTOR_KINDS:
        return None
    try:
        phrases = rule.action(envelope.payload)
        if phrases is None:
            return None
        zh, en = phrases
        waiting = rule.waiting(envelope.payload)
    except (KeyError, TypeError, ValueError) as exc:
        # 坏 payload 不编造短句：这条不上舞台，日志只记类型与 seq（不含内容）
        log_error(logger, logging.WARNING, "事件 %s（seq %s）的 payload 映射不上舞台，跳过",
                  envelope.type, envelope.seq, exc=exc)
        return None
    return {
        "actor": {"kind": envelope.actor.kind, "id": envelope.actor.id},
        "action": zh if stage_locale(locale) == "zh" else en,
        "commission_id": envelope.commission_id,
        "at": envelope.at.isoformat(),
        "event_ref": envelope.event_id,
        "waiting_for_owner": waiting,
    }
