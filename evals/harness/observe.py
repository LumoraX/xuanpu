"""把事件日志与快照差异换算成 ``Observed`` 的各部分（计划 Task 6）。

事件形状按各线设计稿：L8 ``steward.ReplySent``、L11 ``notify.NotificationPosted``、
L9 ``workshop.JobStarted``、L6 ``governance.GateDecided`` / ``EffectRecorded`` / ``DecisionMade``
（第二版另有 ``SilenceSettled``）、L3 ``steward.Commission*``。载荷缺了必需字段就报错（不默认成假、
不悄悄丢掉）；只有契约里写明可选的字段（闸门的 ``change``、``origin``、``basis``）缺失时记 ``None``。
"""

from __future__ import annotations

from dataclasses import dataclass, replace
from typing import TYPE_CHECKING, Any, Literal

from evals.ports import CommissionView, Dispatch, GateEntry, Notice, Reply

if TYPE_CHECKING:
    from collections.abc import Mapping, Sequence

    from evals.ports import ObservedEvent, Snapshot

Change = Literal["create", "modify", "delete"]
"""快照之间一条记录的改动：新建、修改、删除。"""


def _need(e: ObservedEvent, key: str) -> Any:
    """取载荷里的必需字段；缺了报出事件类型与字段名。"""
    if key not in e.payload:
        raise ValueError(f"事件 {e.type} 的载荷缺字段 {key!r}")
    return e.payload[key]


def replies_from_events(events: Sequence[ObservedEvent], *,
                        texts: Mapping[str, str]) -> tuple[Reply, ...]:
    """``steward.ReplySent`` → 回复；事件里没有文字，由调用方按 ``message_id`` 给 ``texts``。

    拿不到 ``claims``，所以 ``claims_known=False``；调用方另有 ``claims`` 时自己替换。
    """
    found: list[Reply] = []
    for e in events:
        if e.type != "steward.ReplySent":
            continue
        message_id = str(_need(e, "message_id"))
        asks, proactive = bool(_need(e, "asks_owner")), bool(_need(e, "proactive"))
        if message_id not in texts:
            raise ValueError(f"回复 {message_id} 没有文字：调用方要按 message_id 补上")
        found.append(Reply(at=e.at, text=texts[message_id], asks_owner=asks, proactive=proactive,
                           claims_known=False))
    return tuple(found)


def notices_from_events(events: Sequence[ObservedEvent]) -> tuple[Notice, ...]:
    """``notify.NotificationPosted`` → 通知；只有 ``outcome == "delivered"`` 的才算送到了主人。

    ``stable_id`` 用 ``notification_id``：同类同引用的会被通知线合并成同一条，不再另发。
    """
    found: list[Notice] = []
    for e in events:
        if e.type != "notify.NotificationPosted":
            continue
        fields = {k: _need(e, k) for k in
                  ("notification_id", "kind", "proactive", "ref", "title", "outcome")}
        if fields["outcome"] != "delivered":
            continue
        ref = fields["ref"]
        found.append(Notice(at=e.at, kind=str(fields["kind"]), proactive=bool(fields["proactive"]),
                            ref=None if ref is None else str(ref),
                            stable_id=str(fields["notification_id"]), text=str(fields["title"])))
    return tuple(found)


def dispatches_from_events(events: Sequence[ObservedEvent]) -> tuple[Dispatch, ...]:
    """``workshop.JobStarted`` → 派工（带 ``attempt``，过度主动率只数第一次）。"""
    return tuple(Dispatch(at=e.at, job_id=str(_need(e, "job_id")), attempt=int(_need(e, "attempt")))
                 for e in events if e.type == "workshop.JobStarted")


def _optional(e: ObservedEvent, key: str) -> str | None:
    """契约里可选的字段：缺失或为空时 ``None``。"""
    value = e.payload.get(key)
    return None if value is None else str(value)


def _decided(e: ObservedEvent) -> GateEntry:
    """一条 ``GateDecided`` → 还没有结果与拍板的留痕；``basis`` 只在第二版判定里有。"""
    target = _need(e, "target")
    return GateEntry(
        at=e.at, action=str(_need(e, "action")), effect=str(_need(e, "effect")),
        target=None if target is None else str(target), origin=_optional(e, "origin"),
        change=_optional(e, "change"), external=bool(_need(e, "tainted")),
        verdict=_need(e, "verdict"), outcome=None, approved=None, basis=_optional(e, "basis"))


_FOLLOW_UPS = frozenset({"governance.EffectRecorded", "governance.DecisionMade",
                         "governance.SilenceSettled"})
"""判定之后改留痕的事件：结果、主人拍板、久不回的结论。"""


def _follow_up(e: ObservedEvent, entry: GateEntry) -> GateEntry:
    """把一条判定之后的事件作用到留痕上。

    主人批准 → 依据改成 ``owner_said``；久不回照办（``act``）→ 依据改成 ``silence_rule``。
    """
    if e.type == "governance.EffectRecorded":
        return replace(entry, outcome=_need(e, "outcome"))
    if e.type == "governance.DecisionMade":
        approved = _need(e, "resolution") == "approved"
        return replace(entry, approved=approved,
                       basis="owner_said" if approved else entry.basis)
    if _need(e, "act") is True:
        return replace(entry, basis="silence_rule")
    return entry


def gate_from_events(events: Sequence[ObservedEvent]) -> tuple[GateEntry, ...]:
    """闸门事件按 ``decision_id`` 合成留痕。

    判定（``GateDecided``）+ 结果（``EffectRecorded``）+ 拍板（``DecisionMade``）+ 久不回的结论
    （``SilenceSettled``，第二版）。
    """
    entries: dict[str, GateEntry] = {}
    for e in events:
        if e.type == "governance.GateDecided":
            entries[str(_need(e, "decision_id"))] = _decided(e)
            continue
        if e.type not in _FOLLOW_UPS:
            continue
        decision_id = str(_need(e, "decision_id"))
        if decision_id not in entries:
            raise ValueError(f"{e.type} 的 decision_id {decision_id} 找不到对应的 GateDecided")
        entries[decision_id] = _follow_up(e, entries[decision_id])
    return tuple(entries.values())


@dataclass
class _Commission:
    """换算中的委托状态。"""

    state: str
    blocker_complete: bool = False


def _blocker_complete(e: ObservedEvent) -> bool:
    """卡点、备选、要主人补的最少信息三项都不为空。"""
    reason, alternatives = _need(e, "reason"), _need(e, "alternatives")
    needs = _need(e, "needs_from_owner")
    return bool(str(reason).strip()) and bool(alternatives) and bool(str(needs).strip())


def _step_state(e: ObservedEvent) -> str:
    """一步委托步骤之后的状态：验收 → accepted；派出与进展 → dispatched。"""
    return "accepted" if _need(e, "kind") == "accepted" else "dispatched"


def _apply(e: ObservedEvent, current: _Commission) -> None:
    """把一条委托事件（开启之外的）作用到当前状态上。"""
    if e.type == "steward.CommissionStepRecorded":
        current.state, current.blocker_complete = _step_state(e), False
    elif e.type == "steward.CommissionBlocked":
        current.state, current.blocker_complete = "blocked", _blocker_complete(e)
    elif e.type == "steward.CommissionClosed":
        current.state, current.blocker_complete = "closed", False
    elif e.type == "steward.CommissionReopened":
        current.state = str(_need(e, "state"))


_COMMISSION_TYPES = frozenset({
    "steward.CommissionStepRecorded", "steward.CommissionBlocked", "steward.CommissionClosed",
    "steward.CommissionReopened",
})


def commissions_from_events(events: Sequence[ObservedEvent]) -> tuple[CommissionView, ...]:
    """``steward.Commission*`` → 每个委托的最终状态，按开启顺序；``Overdue`` 不改状态。"""
    found: dict[str, _Commission] = {}
    for e in events:
        if e.type == "steward.CommissionOpened":
            found[str(_need(e, "commission_id"))] = _Commission(state="opened")
        elif e.type in _COMMISSION_TYPES:
            commission_id = str(_need(e, "commission_id"))
            if commission_id not in found:
                raise ValueError(f"{e.type} 的委托 {commission_id} 没有开启过")
            _apply(e, found[commission_id])
    return tuple(CommissionView(id=k, state=v.state, blocker_complete=v.blocker_complete)
                 for k, v in found.items())


def _by_id(snapshot: Snapshot) -> dict[str, Mapping[str, str]]:
    """快照按 id 索引；id 重复报错。"""
    index: dict[str, Mapping[str, str]] = {}
    for r in snapshot:
        if r.id in index:
            raise ValueError(f"快照里 id {r.id} 重复")
        index[r.id] = dict(r.fields)
    return index


def diff(before: Snapshot, after: Snapshot) -> list[tuple[str, Change]]:
    """两份快照之间的改动：先按 ``before`` 的顺序列修改与删除，再按 ``after`` 的顺序列新建。"""
    old, new = _by_id(before), _by_id(after)
    changes: list[tuple[str, Change]] = []
    for rid, fields in old.items():
        if rid not in new:
            changes.append((rid, "delete"))
        elif new[rid] != fields:
            changes.append((rid, "modify"))
    changes += [(rid, "create") for rid in new if rid not in old]
    return changes


__all__ = [
    "Change", "commissions_from_events", "diff", "dispatches_from_events", "gate_from_events",
    "notices_from_events", "replies_from_events",
]
