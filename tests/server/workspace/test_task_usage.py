"""旧持久执行的用量记账：只有内存控制面与内存身份存储能同步提交；别的组合明确拒绝，不碰别的后端的内部结构。"""

from __future__ import annotations

from copy import deepcopy
from typing import Any

import pytest

from server.contexts.agenda.workspace.models import WorkspaceState
from server.contexts.agenda.workspace.task_usage import TaskUsageUnsupported, bind_memory_usage
from server.contexts.workshop.work_tasks.execution_models import BudgetReservation
from server.kernel.owner.identity import InMemoryIdentityStore
from server.kernel.storage.controlplane import InMemoryControlPlane


class _Store:
    """只记下绑上来的用量提交器的工作台替身。"""

    def __init__(self) -> None:
        """还没绑。"""
        self.sink: Any = None

    def bind_task_usage(self, sink: Any) -> None:
        """记下提交器。"""
        self.sink = sink


class _OtherControlPlane:
    """不是内存实现的控制面（比如单人自托管的 SQLite），没有 ``_usage``。"""


def _states() -> tuple[WorkspaceState, WorkspaceState]:
    """前后两份快照：后一份多了一笔已结算的任务用量。"""
    before = WorkspaceState()
    after = deepcopy(before)
    reservation = BudgetReservation(reservation_id="r1", task_id="t1", grant_id="g1", attempt_no=1,
                                    day="2026-12-02", upper_bound=100, state="settled",
                                    input_tokens=30, output_tokens=20, at=1.0)
    after.task_reservations["r1"] = reservation.model_dump(mode="json")
    return before, after


def test_non_memory_control_plane_refuses_task_usage() -> None:
    """内存工作台配非内存控制面：没有用量变化照常放行，有用量要记就明确拒绝（不是 AttributeError）。"""
    store = _Store()
    control = _OtherControlPlane()
    bind_memory_usage(store, control, InMemoryIdentityStore(InMemoryControlPlane()))
    before, after = _states()
    store.sink("acme", "usr_a", before, deepcopy(before))()  # 没有用量：照常
    with pytest.raises(TaskUsageUnsupported, match="SQLite"):
        store.sink("acme", "usr_a", before, after)


def test_memory_pair_commits_both_ledgers() -> None:
    """内存控制面配内存身份存储：两本用量一起提交。"""
    store = _Store()
    control = InMemoryControlPlane()
    identity = InMemoryIdentityStore(control)
    bind_memory_usage(store, control, identity)
    before, after = _states()
    commit = store.sink("acme", "usr_a", before, after)
    commit()
    assert control._usage[("acme", "2026-12-02")].total_tokens > 0  # noqa: SLF001
    assert identity._usage[("acme", "2026-12-02", "usr_a")].turns == 1  # noqa: SLF001
