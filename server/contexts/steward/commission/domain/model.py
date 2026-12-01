"""委托聚合的纯规则：``decide_*`` 校验并产出变化，``apply_event`` 是唯一改状态的地方。

快照只经 ``apply_event`` 产生，所以按事件重放得到的记录与快照逐字段相同由构造保证。
本模块不碰 IO、不取时间、不造 id：它们都由调用方传入。
"""

from __future__ import annotations

from collections.abc import Iterable, Mapping  # noqa: TC003
from dataclasses import dataclass, replace
from datetime import UTC, datetime, timedelta
from typing import Any

from server.contexts.steward.commission import events as ev
from server.contexts.steward.commission.api import (
    Blocker,
    Commission,
    CommissionState,
    CommissionStep,
    blocker_needs_owner,
)
from server.kernel.errors import ConflictError
from server.kernel.events.registry import registered

REOPEN_WINDOW = timedelta(days=30)
"""收口之后多久内还能重开。"""

_SUMMARY_LIMIT = 80
_TS_FORMAT = "%Y-%m-%dT%H:%M:%S.%fZ"
"""定宽 UTC 时间格式：字符串序即时间序。"""


@dataclass(frozen=True)
class CommissionRecord:
    """委托的聚合记录：委托本身加上折叠过程中的簿记。"""

    commission: Commission
    revision: int
    """应用过的变化数（不算 Overdue）。"""
    closed_from: CommissionState | None
    closed_at: datetime | None
    overdue_revision: int | None
    """已经发过超期提醒的最近一版。"""


@dataclass(frozen=True)
class Change:
    """一次决定的结果：要落的事件（类型加 JSON 形状的 payload）与应用后的记录。"""

    type: str
    payload: dict[str, Any]
    record: CommissionRecord


def summary_of(brief: str) -> str:
    """压平空白，超过 80 字截成前 79 字加「…」。"""
    text = " ".join(brief.split())
    if len(text) <= _SUMMARY_LIMIT:
        return text
    return text[: _SUMMARY_LIMIT - 1] + "…"


# ---------------------------------------------------------------- 决定

def _dump(event: Any) -> dict[str, Any]:
    """事件模型转落库的 JSON 形状。"""
    dumped: dict[str, Any] = event.model_dump(mode="json", by_alias=True)
    return dumped


def _change(prev: CommissionRecord | None, type_: str, event: Any) -> Change:
    """拼 payload，再经 ``apply_event`` 得到新记录。"""
    payload = _dump(event)
    return Change(type_, payload, apply_event(prev, type_, payload))


def _require_open(record: CommissionRecord, action: str) -> None:
    """closed 是终态：除重开外任何操作都冲突。"""
    if record.commission.state == "closed":
        raise ConflictError(f"委托 {record.commission.id} 已收口，不能{action}")


def decide_open(commission_id: str, brief: str, source_message_id: str,
                at: datetime) -> Change:
    """接下一件委托。"""
    event = ev.CommissionOpened(commission_id=commission_id, brief=brief,
                                source_message_id=source_message_id, at=at)
    return _change(None, "steward.CommissionOpened", event)


def decide_advance(record: CommissionRecord, step: CommissionStep, at: datetime) -> Change:
    """往前走一步，照 ``CommissionApi`` 文档串的转换表。"""
    _require_open(record, "再往前走")
    state = record.commission.state
    allowed = {"dispatched": ("opened", "blocked"), "accepted": ("dispatched",),
               "progress": ("opened", "dispatched", "accepted", "blocked")}
    if state not in allowed[step.kind]:
        raise ConflictError(f"委托 {record.commission.id} 在 {state} 状态不能 {step.kind}")
    event = ev.CommissionStepRecorded(
        commission_id=record.commission.id, kind=step.kind, summary=step.summary,
        ref=step.ref, expect_by=step.expect_by, at=at)
    return _change(record, "steward.CommissionStepRecorded", event)


def decide_block(record: CommissionRecord, blocker: Blocker, at: datetime) -> Change:
    """标记卡住：只从 opened、dispatched；三项都要有实际内容。"""
    _require_open(record, "标记卡住")
    if record.commission.state not in ("opened", "dispatched"):
        raise ConflictError(
            f"委托 {record.commission.id} 在 {record.commission.state} 状态不能卡住")
    reason = blocker.reason.strip()
    needs = blocker.needs_from_owner.strip()
    alternatives = [a.strip() for a in blocker.alternatives if a.strip()]
    if not reason or not needs or not alternatives:
        raise ValueError("卡点必须同时给出非空的原因、备选路径与需要主人补的信息")
    event = ev.CommissionBlocked(
        commission_id=record.commission.id, reason=reason, alternatives=alternatives,
        needs_from_owner=needs, needs_owner=blocker_needs_owner(blocker), at=at)
    return _change(record, "steward.CommissionBlocked", event)


def decide_close(record: CommissionRecord, outcome: str, at: datetime) -> Change:
    """收口：任何未收口的状态都行。"""
    _require_open(record, "再收口")
    event = ev.CommissionClosed(commission_id=record.commission.id, outcome=outcome,
                                summary=summary_of(record.commission.brief), at=at)
    return _change(record, "steward.CommissionClosed", event)


def decide_reopen(record: CommissionRecord, at: datetime) -> Change:
    """收口 30 天内重开，回到收口前的状态。"""
    if record.commission.state != "closed" or record.closed_from is None \
            or record.closed_at is None:
        raise ConflictError(f"委托 {record.commission.id} 没有收口，不能重开")
    if at - record.closed_at > REOPEN_WINDOW:
        raise ConflictError(f"委托 {record.commission.id} 收口已超过 30 天，不能重开")
    event = ev.CommissionReopened(commission_id=record.commission.id,
                                  state=record.closed_from, at=at)  # type: ignore[arg-type]
    return _change(record, "steward.CommissionReopened", event)


def decide_overdue(record: CommissionRecord, *, revision: int, expect_by: datetime,
                   at: datetime) -> Change | None:
    """超期提醒：已收口、版本已过期、或这一版已发过都不再发（返回 None）。"""
    if record.commission.state == "closed" or revision != record.revision \
            or record.overdue_revision == revision:
        return None
    event = ev.CommissionOverdue(commission_id=record.commission.id, expect_by=expect_by,
                                 revision=revision, at=at)
    return _change(record, "steward.CommissionOverdue", event)


# ---------------------------------------------------------------- 折叠

def _validated(type_: str, payload: Mapping[str, Any]) -> Any:
    """用登记的模型校验 payload（接受 JSON 形状，如 ISO 字符串）。"""
    return registered(type_).model_validate(dict(payload))


def _utc(value: datetime) -> datetime:
    """统一成 UTC，保证重放与快照的时间值一致。"""
    return value.astimezone(UTC)


def _need(record: CommissionRecord | None, type_: str) -> CommissionRecord:
    """除 Opened 外，事件必须落在已有记录上。"""
    if record is None:
        raise ValueError(f"{type_} 之前没有 steward.CommissionOpened")
    return record


def apply_event(record: CommissionRecord | None, type: str,  # noqa: A002
                payload: Mapping[str, Any]) -> CommissionRecord:
    """把一个事件折进记录；不校验转换表（那是 ``decide_*`` 的事）。"""
    event = _validated(type, payload)
    if isinstance(event, ev.CommissionOpened):
        if record is not None:
            raise ValueError("steward.CommissionOpened 只能是第一个事件")
        at = _utc(event.at)
        commission = Commission(
            id=event.commission_id, brief=event.brief, state="opened",
            source_message_id=event.source_message_id, opened_at=at, updated_at=at,
            last_step=None, blocker=None, outcome=None)
        return CommissionRecord(commission, 1, None, None, None)
    prev = _need(record, type)
    if isinstance(event, ev.CommissionOverdue):
        return replace(prev, overdue_revision=event.revision)  # 不算一版，不动委托本身
    return replace(_fold(prev, event), revision=prev.revision + 1)


def _fold(prev: CommissionRecord, event: Any) -> CommissionRecord:
    """折叠改变委托状态的事件（修订号由调用方加一）。"""
    commission = prev.commission
    at = _utc(event.at)
    if isinstance(event, ev.CommissionStepRecorded):
        step = CommissionStep(
            event.kind, event.summary, event.ref,
            None if event.expect_by is None else _utc(event.expect_by))
        if event.kind == "dispatched" or (event.kind == "progress"
                                          and commission.state == "blocked"):
            state: CommissionState = "dispatched"
        elif event.kind == "accepted":
            state = "accepted"
        else:
            state = commission.state
        # 离开 blocked 时清掉卡点
        blocker = commission.blocker if state == "blocked" else None
        return replace(prev, commission=replace(
            commission, state=state, updated_at=at, last_step=step, blocker=blocker))
    if isinstance(event, ev.CommissionBlocked):
        blocker = Blocker(event.reason, tuple(event.alternatives), event.needs_from_owner)
        return replace(prev, commission=replace(
            commission, state="blocked", updated_at=at, blocker=blocker))
    if isinstance(event, ev.CommissionClosed):
        # 卡点随收口保留，重开回 blocked 时才还在；重开回别的状态会清掉
        return replace(prev, closed_from=commission.state, closed_at=at,
                       commission=replace(commission, state="closed", updated_at=at,
                                          outcome=event.outcome))
    if isinstance(event, ev.CommissionReopened):
        blocker = commission.blocker if event.state == "blocked" else None
        return replace(prev, closed_from=None, closed_at=None, commission=replace(
            commission, state=event.state, updated_at=at, blocker=blocker, outcome=None))
    raise ValueError(f"委托不处理事件 {type(event).__name__}")


def replay(events: Iterable[tuple[str, Mapping[str, Any]]]) -> CommissionRecord:
    """按序折叠一串 ``(类型, payload)``；空序列抛 ``ValueError``。"""
    record: CommissionRecord | None = None
    for type_, payload in events:
        record = apply_event(record, type_, payload)
    if record is None:
        raise ValueError("没有事件可重放")
    return record


# ---------------------------------------------------------------- 快照

def _ts(value: datetime | None) -> str | None:
    """定宽 UTC 字符串。"""
    return None if value is None else _utc(value).strftime(_TS_FORMAT)


def _dt(value: str | None) -> datetime | None:
    """还原 ``_ts`` 的字符串。"""
    return None if value is None else datetime.fromisoformat(value)


def to_body(record: CommissionRecord) -> dict[str, Any]:
    """记录转存储 body；顶层有 ``state``、``opened_at`` 供查询与排序。"""
    c = record.commission
    step = c.last_step
    blocker = c.blocker
    return {
        "id": c.id, "brief": c.brief, "state": c.state,
        "source_message_id": c.source_message_id,
        "opened_at": _ts(c.opened_at), "updated_at": _ts(c.updated_at),
        "last_step": None if step is None else {
            "kind": step.kind, "summary": step.summary, "ref": step.ref,
            "expect_by": _ts(step.expect_by)},
        "blocker": None if blocker is None else {
            "reason": blocker.reason, "alternatives": list(blocker.alternatives),
            "needs_from_owner": blocker.needs_from_owner},
        "outcome": c.outcome, "revision": record.revision,
        "closed_from": record.closed_from, "closed_at": _ts(record.closed_at),
        "overdue_revision": record.overdue_revision,
    }


def from_body(body: Mapping[str, Any]) -> CommissionRecord:
    """存储 body 还原成记录。"""
    step = body["last_step"]
    blocker = body["blocker"]
    opened_at = _dt(body["opened_at"])
    updated_at = _dt(body["updated_at"])
    if opened_at is None or updated_at is None:
        raise ValueError("委托快照缺 opened_at / updated_at")
    commission = Commission(
        id=body["id"], brief=body["brief"], state=body["state"],
        source_message_id=body["source_message_id"], opened_at=opened_at,
        updated_at=updated_at,
        last_step=None if step is None else CommissionStep(
            step["kind"], step["summary"], step["ref"], _dt(step["expect_by"])),
        blocker=None if blocker is None else Blocker(
            blocker["reason"], tuple(blocker["alternatives"]), blocker["needs_from_owner"]),
        outcome=body["outcome"])
    return CommissionRecord(commission, body["revision"], body["closed_from"],
                            _dt(body["closed_at"]), body["overdue_revision"])
