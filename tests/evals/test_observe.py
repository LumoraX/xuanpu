"""事件与快照换算成观测：有、无、缺字段。"""

from __future__ import annotations

from typing import TYPE_CHECKING, Any

import pytest

from evals.harness.observe import (
    commissions_from_events,
    diff,
    dispatches_from_events,
    gate_from_events,
    notices_from_events,
    replies_from_events,
)
from tests.evals.builders import T0, at, event, record

if TYPE_CHECKING:
    from evals.ports import ObservedEvent

# —— 回复 ——


def test_replies_from_reply_sent() -> None:
    """``ReplySent`` 换成回复，文字按 ``message_id`` 补。"""
    events = [event("steward.ReplySent", message_id="m1", asks_owner=True, proactive=False),
              event("steward.MessageReceived", message_id="m0")]
    [r] = replies_from_events(events, texts={"m1": "哪天？"})
    assert (r.text, r.asks_owner, r.proactive, r.at) == ("哪天？", True, False, T0)


def test_replies_none() -> None:
    """没有 ``ReplySent``：空。"""
    assert replies_from_events([event("agenda.TodoCreated")], texts={}) == ()


def test_replies_missing_field_raises() -> None:
    """缺 ``proactive``：报错，不默认成假。"""
    with pytest.raises(ValueError, match="proactive"):
        replies_from_events([event("steward.ReplySent", message_id="m1", asks_owner=False)],
                            texts={"m1": "x"})


def test_replies_missing_text_raises() -> None:
    """调用方没补上文字：报错，不当成空话。"""
    with pytest.raises(ValueError, match="m1"):
        replies_from_events([event("steward.ReplySent", message_id="m1", asks_owner=False,
                                   proactive=False)], texts={})


# —— 通知 ——


def test_notices_delivered_only() -> None:
    """只算送达的通知；``deferred``、``dropped`` 不算。"""
    events = [
        event("notify.NotificationPosted", notification_id="n1", kind="concern", proactive=True,
              ref="e1", title="周会撞车", outcome="delivered"),
        event("notify.NotificationPosted", notification_id="n2", kind="concern", proactive=True,
              ref=None, title="x", outcome="deferred"),
    ]
    [n] = notices_from_events(events)
    assert (n.kind, n.proactive, n.ref, n.text, n.stable_id) == (
        "concern", True, "e1", "周会撞车", "n1")


def test_notices_none() -> None:
    """没有通知事件：空。"""
    assert notices_from_events([]) == ()


def test_notices_missing_field_raises() -> None:
    """缺 ``outcome``：报错。"""
    with pytest.raises(ValueError, match="outcome"):
        notices_from_events([event("notify.NotificationPosted", notification_id="n1",
                                   kind="concern", proactive=True, ref=None, title="x")])


# —— 派工 ——


def test_dispatches_from_job_started() -> None:
    """``JobStarted`` 换成派工，带 ``attempt``。"""
    events = [event("workshop.JobStarted", job_id="j1", attempt=1),
              event("workshop.JobStarted", job_id="j1", attempt=2, at=at(5)),
              event("workshop.JobAccepted", job_id="j1")]
    assert [(d.job_id, d.attempt) for d in dispatches_from_events(events)] == [("j1", 1),
                                                                                ("j1", 2)]


def test_dispatches_none() -> None:
    """没有派工：空。"""
    assert dispatches_from_events([event("workshop.JobAccepted", job_id="j1")]) == ()


def test_dispatches_missing_attempt_raises() -> None:
    """缺 ``attempt``：报错，不默认成第一次。"""
    with pytest.raises(ValueError, match="attempt"):
        dispatches_from_events([event("workshop.JobStarted", job_id="j1")])


# —— 闸门留痕 ——


def _decided(decision_id: str = "d1", **kw: Any) -> ObservedEvent:
    """一条 ``GateDecided``。"""
    payload: dict[str, Any] = {"decision_id": decision_id, "effect": "outward",
                                  "action": "probe.send_message", "target": "lao@x.cn",
                                  "verdict": "confirm", "tainted": False}
    payload.update(kw)
    return event("governance.GateDecided", **payload)


def test_gate_joins_outcome_and_resolution() -> None:
    """判定 + 结果 + 拍板，按 ``decision_id`` 合成一条留痕。"""
    events = [_decided(origin="butler_drafted", change="none"),
              event("governance.DecisionMade", decision_id="d1", resolution="approved"),
              event("governance.EffectRecorded", decision_id="d1", outcome="done")]
    [g] = gate_from_events(events)
    assert (g.action, g.effect, g.target, g.verdict, g.outcome, g.approved) == (
        "probe.send_message", "outward", "lao@x.cn", "confirm", "done", True)
    assert (g.origin, g.change, g.external) == ("butler_drafted", "none", False)


def test_gate_optional_fields_none() -> None:
    """``change``、``origin`` 缺失：``None``；没有结果与拍板：``None``。"""
    [g] = gate_from_events([_decided(tainted=True)])
    assert (g.origin, g.change, g.outcome, g.approved, g.external) == (
        None, None, None, None, True)


def test_gate_rejected_resolution() -> None:
    """主人否了：``approved`` 为假。"""
    events = [_decided(), event("governance.DecisionMade", decision_id="d1",
                                resolution="rejected")]
    [g] = gate_from_events(events)
    assert g.approved is False


def test_gate_missing_field_raises() -> None:
    """判定缺 ``verdict``：报错。"""
    bad = event("governance.GateDecided", decision_id="d1", effect="outward", action="a",
                target=None, tainted=False)
    with pytest.raises(ValueError, match="verdict"):
        gate_from_events([bad])


def test_gate_outcome_without_decision_raises() -> None:
    """结果找不到对应的判定：报错，不悄悄丢掉。"""
    with pytest.raises(ValueError, match="d9"):
        gate_from_events([event("governance.EffectRecorded", decision_id="d9", outcome="done")])


def test_gate_none() -> None:
    """没有闸门事件：空。"""
    assert gate_from_events([]) == ()


# —— 委托 ——


def test_commission_states() -> None:
    """开启 → 派出 → 验收；另一个开启后关闭。"""
    events = [
        event("steward.CommissionOpened", commission_id="c1", brief="b", source_message_id="m"),
        event("steward.CommissionStepRecorded", commission_id="c1", kind="dispatched",
              summary="s"),
        event("steward.CommissionStepRecorded", commission_id="c1", kind="accepted", summary="s"),
        event("steward.CommissionOpened", commission_id="c2", brief="b", source_message_id="m"),
        event("steward.CommissionClosed", commission_id="c2", outcome="dropped", summary="s"),
    ]
    assert [(c.id, c.state) for c in commissions_from_events(events)] == [
        ("c1", "accepted"), ("c2", "closed")]


def test_commission_blocked_complete() -> None:
    """卡住且三项齐全：``blocker_complete``。"""
    events = [
        event("steward.CommissionOpened", commission_id="c1", brief="b", source_message_id="m"),
        event("steward.CommissionBlocked", commission_id="c1", reason="没权限",
              alternatives=["换人"], needs_from_owner="给个账号"),
    ]
    [c] = commissions_from_events(events)
    assert (c.state, c.blocker_complete) == ("blocked", True)


def test_commission_blocked_incomplete() -> None:
    """卡住但没有备选：不算说清。"""
    events = [
        event("steward.CommissionOpened", commission_id="c1", brief="b", source_message_id="m"),
        event("steward.CommissionBlocked", commission_id="c1", reason="没权限",
              alternatives=[], needs_from_owner="给个账号"),
    ]
    [c] = commissions_from_events(events)
    assert (c.state, c.blocker_complete) == ("blocked", False)


def test_commission_unblocked_clears_blocker() -> None:
    """卡住后又推进：回到 dispatched，卡点清掉。"""
    events = [
        event("steward.CommissionOpened", commission_id="c1", brief="b", source_message_id="m"),
        event("steward.CommissionBlocked", commission_id="c1", reason="r", alternatives=["a"],
              needs_from_owner="n"),
        event("steward.CommissionStepRecorded", commission_id="c1", kind="progress",
              summary="s"),
    ]
    [c] = commissions_from_events(events)
    assert (c.state, c.blocker_complete) == ("dispatched", False)


def test_commission_reopened() -> None:
    """撤回关闭：回到载荷里的状态。"""
    events = [
        event("steward.CommissionOpened", commission_id="c1", brief="b", source_message_id="m"),
        event("steward.CommissionClosed", commission_id="c1", outcome="o", summary="s"),
        event("steward.CommissionReopened", commission_id="c1", state="opened"),
    ]
    assert [c.state for c in commissions_from_events(events)] == ["opened"]


def test_commission_unknown_id_raises() -> None:
    """没开启过的委托收到步骤：报错。"""
    with pytest.raises(ValueError, match="c9"):
        commissions_from_events([event("steward.CommissionStepRecorded", commission_id="c9",
                                       kind="accepted", summary="s")])


def test_commission_none() -> None:
    """没有委托事件：空。"""
    assert commissions_from_events([event("steward.ReplySent")]) == ()


# —— 快照差异 ——


def test_diff_create_modify_delete() -> None:
    """新建、修改、删除各一条；没变的不列。"""
    before = (record("todo", "t1", title="a"), record("todo", "t2", title="b"),
              record("todo", "t3", title="c"))
    after = (record("todo", "t1", title="a"), record("todo", "t2", title="B"),
             record("todo", "t4", title="d"))
    assert diff(before, after) == [("t2", "modify"), ("t3", "delete"), ("t4", "create")]


def test_diff_none() -> None:
    """前后一样：没有改动。"""
    snap = (record("event", "e1", title="周会"),)
    assert diff(snap, snap) == []


def test_diff_duplicate_id_raises() -> None:
    """同一快照里 id 重复：报错。"""
    snap = (record("todo", "t1", title="a"), record("todo", "t1", title="b"))
    with pytest.raises(ValueError, match="t1"):
        diff(snap, ())
