"""委托领域规则：转换表、重开窗口、事件重放与快照一致。"""

from __future__ import annotations

import json
import random
from datetime import UTC, datetime, timedelta

import pytest

from server.contexts.steward.commission import events as ev
from server.contexts.steward.commission.api import (
    Blocker,
    CommissionStep,
    blocker_needs_owner,
)
from server.contexts.steward.commission.domain.model import (
    REOPEN_WINDOW,
    Change,
    CommissionRecord,
    decide_advance,
    decide_block,
    decide_close,
    decide_open,
    decide_overdue,
    decide_reopen,
    from_body,
    replay,
    summary_of,
    to_body,
)
from server.kernel.errors import ConflictError
from server.kernel.events.registry import registered

T0 = datetime(2026, 12, 1, 8, 30, tzinfo=UTC)
BLOCKER = Blocker("缺证件", ("改天",), "护照号")


def step(kind: str, **kw: object) -> CommissionStep:
    """造一步。"""
    return CommissionStep(kind, "步", **kw)  # type: ignore[arg-type]


def opened() -> CommissionRecord:
    """一件刚接的委托。"""
    return decide_open("c1", "订机票", "m1", T0).record


def test_full_path_opened_dispatched_blocked_dispatched_accepted_closed() -> None:
    """走完整条路，并且重放得到同一个记录。"""
    changes = [decide_open("c1", "订机票", "m1", T0)]
    for fn in (lambda r: decide_advance(r, step("dispatched"), T0),
               lambda r: decide_block(r, BLOCKER, T0),
               lambda r: decide_advance(r, step("dispatched"), T0),
               lambda r: decide_advance(r, step("accepted"), T0),
               lambda r: decide_close(r, "已订", T0)):
        changes.append(fn(changes[-1].record))
    states = [c.record.commission.state for c in changes]
    assert states == ["opened", "dispatched", "blocked", "dispatched", "accepted", "closed"]
    assert changes[2].record.commission.blocker is not None
    assert changes[3].record.commission.blocker is None
    assert replay((c.type, c.payload) for c in changes) == changes[-1].record
    assert changes[-1].payload["summary"] == "订机票"


def test_transition_table_rejections() -> None:
    """转换表里不合法的格子都抛 ConflictError。"""
    r0 = opened()
    with pytest.raises(ConflictError):
        decide_advance(r0, step("accepted"), T0)
    r1 = decide_advance(r0, step("dispatched"), T0).record
    with pytest.raises(ConflictError):
        decide_advance(r1, step("dispatched"), T0)
    r2 = decide_block(r1, BLOCKER, T0).record
    for bad in (lambda: decide_block(r2, BLOCKER, T0),
                lambda: decide_advance(r2, step("accepted"), T0)):
        with pytest.raises(ConflictError):
            bad()
    r3 = decide_advance(decide_advance(r2, step("dispatched"), T0).record,
                        step("accepted"), T0).record
    with pytest.raises(ConflictError):
        decide_block(r3, BLOCKER, T0)
    closed = decide_close(r3, "完", T0).record
    for bad in (lambda: decide_advance(closed, step("progress"), T0),
                lambda: decide_block(closed, BLOCKER, T0),
                lambda: decide_close(closed, "再", T0)):
        with pytest.raises(ConflictError):
            bad()


def test_progress_keeps_state_and_unblocks() -> None:
    """progress 在 opened 保持状态，在 blocked 变 dispatched 并清卡点。"""
    r0 = opened()
    assert decide_advance(r0, step("progress"), T0).record.commission.state == "opened"
    blocked = decide_block(r0, BLOCKER, T0).record
    resumed = decide_advance(blocked, step("progress"), T0).record.commission
    assert resumed.state == "dispatched" and resumed.blocker is None


def test_block_requires_alternatives() -> None:
    """备选全是空白、或原因空白，decide_block 抛 ValueError。"""
    with pytest.raises(ValueError):
        Blocker("x", (), "y")
    with pytest.raises(ValueError):
        decide_block(opened(), Blocker("x", ("   ",), "护照"), T0)
    with pytest.raises(ValueError):
        decide_block(opened(), Blocker("  ", ("a",), "护照"), T0)


def test_reopen_within_30_days_restores_state() -> None:
    """30 天内重开回到收口前的状态，并清空 outcome。"""
    blocked = decide_block(opened(), BLOCKER, T0).record
    closed = decide_close(blocked, "弃", T0).record
    back = decide_reopen(closed, T0 + REOPEN_WINDOW)
    assert back.record.commission.state == "blocked"
    assert back.record.commission.outcome is None
    assert back.record.closed_from is None and back.record.closed_at is None
    with pytest.raises(ConflictError):
        decide_reopen(back.record, T0)  # 没收口不能重开


def test_reopen_after_30_days_rejected() -> None:
    """超过 30 天抛 ConflictError。"""
    closed = decide_close(opened(), "弃", T0).record
    with pytest.raises(ConflictError):
        decide_reopen(closed, T0 + REOPEN_WINDOW + timedelta(seconds=1))


def _random_run(seed: int) -> tuple[list[Change], CommissionRecord]:
    """随机跑 200 次操作，返回成功的变化与最终记录。"""
    rng = random.Random(seed)
    changes = [decide_open("c1", "订机票  \n 去北京" * 10, "m1", T0)]
    record = changes[0].record
    now = T0
    for _ in range(200):
        now += timedelta(hours=rng.randint(1, 40))
        pick = rng.choice([0, 0, 1, 1, 1, 2, 3, 3, 3, 4, 5, 5, 6, 6])
        if pick in (2, 4) and rng.random() < 0.8:
            continue  # accepted 与收口放慢，让更多时间花在中间状态
        expect = now + timedelta(days=1) if rng.random() < 0.5 else None
        try:
            if pick < 3:
                kind = ("dispatched", "progress", "accepted")[pick]
                change: Change | None = decide_advance(
                    record, step(kind, ref="r" if expect else None, expect_by=expect), now)
            elif pick == 3:
                change = decide_block(record, BLOCKER, now)
            elif pick == 4:
                change = decide_close(record, "结果", now)
            elif pick == 5:
                change = decide_reopen(record, now)
            else:
                change = decide_overdue(record, revision=record.revision,
                                        expect_by=now, at=now)
        except ConflictError:
            continue
        if change is not None:
            changes.append(change)
            record = change.record
    return changes, record


def test_replay_equals_snapshot_random_ops() -> None:
    """快照与重放一致，JSON 往返 payload 之后仍一致，body 往返无损。"""
    changes, final = _random_run(7)
    assert len(changes) > 30
    assert len({c.type for c in changes}) == 6  # 六种事件都跑到了
    events = [(c.type, c.payload) for c in changes]
    assert to_body(replay(events)) == to_body(final)
    trip = [(t, registered(t).model_validate(json.loads(json.dumps(p))).model_dump(
        mode="json", by_alias=True)) for t, p in events]
    assert to_body(replay(trip)) == to_body(final)
    assert from_body(json.loads(json.dumps(to_body(final)))) == final
    assert {"state", "opened_at"} <= set(to_body(final))


def test_overdue_only_for_current_revision_once() -> None:
    """只对当前版本发一次；版本变了、或已收口，不再发。"""
    r = decide_advance(opened(), step("dispatched", expect_by=T0), T0).record
    assert decide_overdue(r, revision=r.revision - 1, expect_by=T0, at=T0) is None
    first = decide_overdue(r, revision=r.revision, expect_by=T0, at=T0)
    assert first is not None and first.record.revision == r.revision
    assert decide_overdue(first.record, revision=r.revision, expect_by=T0, at=T0) is None
    moved = decide_advance(first.record, step("progress"), T0).record
    assert decide_overdue(moved, revision=moved.revision, expect_by=T0, at=T0) is not None
    closed = decide_close(moved, "完", T0).record
    assert decide_overdue(closed, revision=closed.revision, expect_by=T0, at=T0) is None


def test_blocker_needs_owner() -> None:
    """「无」之类不需要主人出手。"""
    assert not blocker_needs_owner(Blocker("r", ("a",), "无"))
    assert not blocker_needs_owner(Blocker("r", ("a",), " None "))
    assert blocker_needs_owner(Blocker("r", ("a",), "护照号"))


def test_summary_of() -> None:
    """压平空白，超 80 字截成 79 + 省略号。"""
    assert summary_of("a \n b") == "a b"
    assert summary_of("x" * 80) == "x" * 80
    assert summary_of("x" * 81) == "x" * 79 + "…"


def test_event_models_forbid_extra() -> None:
    """六个事件模型都禁止多余字段，类型名统一前缀。"""
    models = [ev.CommissionOpened, ev.CommissionStepRecorded, ev.CommissionBlocked,
              ev.CommissionOverdue, ev.CommissionClosed, ev.CommissionReopened]
    for m in models:
        assert m.model_config["extra"] == "forbid"
    names = {f"steward.{m.__name__}" for m in models}
    assert all(n.startswith("steward.Commission") for n in names)
    assert registered("steward.CommissionReopened") is ev.CommissionReopened
