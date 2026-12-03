"""内存双账本的准备提交；PG在已有SQL事务内直接更新。

只有控制面与身份存储都是内存实现时，才能在无 await 区间同步提交两本用量（直接改它们的内部字典）。
别的组合（单人自托管的 SQLite 控制面配内存工作台）没有这条同步路径：有任务用量要记时明确拒绝，
不去碰别的后端的内部结构，也不悄悄丢掉用量。
"""
from __future__ import annotations

from dataclasses import replace
from typing import TYPE_CHECKING, Any

from server.contexts.workshop.work_tasks.budget_store import usage_deltas
from server.kernel.errors import RuntimeUnavailableError
from server.kernel.owner.identity import InMemoryIdentityStore
from server.kernel.owner.identity.models import UserUsageRecord
from server.kernel.storage.controlplane import InMemoryControlPlane
from server.kernel.storage.controlplane.models import UsageRecord

if TYPE_CHECKING:
    from collections.abc import Callable

    from server.contexts.agenda.workspace.models import WorkspaceState


class TaskUsageUnsupported(RuntimeUnavailableError):
    """这种存储组合记不了持久任务的用量（旧持久执行只支持内存或 Postgres 控制面）。"""

    code = "task_usage_unsupported"


def bind_memory_usage(store: Any, control: Any, identity: Any) -> None:
    """仅明确声明内存接口的后端安装同步原子提交器；内存工作台配非内存账本时装拒绝器。"""
    if not hasattr(store, 'bind_task_usage'):
        return
    if not (isinstance(control, InMemoryControlPlane) and isinstance(identity, InMemoryIdentityStore)):
        store.bind_task_usage(_refuse_usage)
        return

    def prepare(tenant: str, user: str, old: WorkspaceState, state: WorkspaceState) -> Callable[[], None]:
        """所有数值先验证，再在无await区间提交两本用量。"""
        tenants: dict[str, UsageRecord] = {}
        users: dict[str, UserUsageRecord] = {}
        for day, (inputs, outputs, total, turns) in usage_deltas(old, state).items():
            current = control._usage.get((tenant, day), UsageRecord(tenant, day))
            employee = identity._usage.get((tenant, day, user), UserUsageRecord(tenant, day, user))
            tenants[day] = replace(current, input_tokens=current.input_tokens + inputs,
                output_tokens=current.output_tokens + outputs, total_tokens=current.total_tokens + total,
                turns=current.turns + turns)
            users[day] = replace(employee, input_tokens=employee.input_tokens + inputs,
                output_tokens=employee.output_tokens + outputs, total_tokens=employee.total_tokens + total,
                turns=employee.turns + turns)

        def commit() -> None:
            """员工事务与审计成功后一次提交，不能出现半本账。"""
            for day in tenants:
                control._usage[(tenant, day)] = tenants[day]
                identity._usage[(tenant, day, user)] = users[day]

        return commit

    store.bind_task_usage(prepare)


def _refuse_usage(tenant: str, user: str, old: WorkspaceState, state: WorkspaceState) -> Callable[[], None]:
    """没有用量变化照常放行；有用量要记就在事务提交前拒绝（审计与工作台状态都还没写）。"""
    del tenant, user
    if not usage_deltas(old, state):
        return lambda: None
    raise TaskUsageUnsupported("旧持久执行的任务用量只能记在内存或 Postgres 控制面上；单人自托管（SQLite）不支持旧持久执行")
