"""控制面存储夹具 ``sqlite``：单人自托管的 SQLite 控制面（单人存储线 L2）。

每条用例在 ``tmp_path_factory`` 下开一个新库；身份存储是绑在 ``control.legacy``（内嵌的内存控制面）
上的内存实现，与 ``open_sqlite_control_plane`` 的装配一致。

``SKIPPED`` 是一张显式的跳过表：只收「B 层内存固有差异」——用例测的是旧 ``/v1`` 子存储（B 层）
依赖内存控制面内部结构的行为、要求 B 层的留痕或用量进 A 层的表，或为了故障注入伸进 Postgres 与内存
控制面的私有属性。SQLite 模式下 B 层是内存实现、旧功能启动即拒、没有旧 ``/v1`` 登录（L2 设计稿
第 5.1 节三道约束），这些行为在 SQLite 模式里本来就到不了。A 层方法与四个内核子存储的失败不进这张表，
一律当实现的错修掉。
"""

from __future__ import annotations

from contextlib import asynccontextmanager
from typing import TYPE_CHECKING

import pytest

from server.kernel.owner.identity import InMemoryIdentityStore
from server.kernel.storage.controlplane.sqlite import SqliteControlPlane
from tests.support.stores import register_store_fixture

if TYPE_CHECKING:
    from collections.abc import AsyncIterator

    from tests.support.stores import StorePair

_LEGACY_AUDIT = (
    "B 层 {store} 的留痕写进内嵌内存控制面 legacy 的列表，不进 SQLite 留痕表，"
    "query_audit 看不到；旧功能在 SQLite 模式下启动即拒、没有 /v1 登录（设计稿 5.1 约束 1、2）")
_TASK_USAGE = (
    "持久任务预算经 contexts/agenda/workspace/task_usage.py 直接读写内存控制面私有的 "
    "control._usage；只有 durable_execution 打开时才会写 task_reservations，"
    "SQLite 模式下该功能启动即拒（设计稿 5.1 约束 1）")
_FAULT_INJECTION = (
    "故障注入伸进 Postgres 控制面的 _namespace/_pool 或内存控制面的 {attr} 私有属性，"
    "SQLite 控制面没有；被测的是 B 层 {store} 的审计回滚，SQLite 模式下不可达")

SKIPPED: dict[str, str] = {
    "tests/server/r3_contract/test_consent.py::test_connection_audit_survives_read_transactions":
        _LEGACY_AUDIT.format(store="connection_store"),
    "tests/server/r4_contract/test_outcome_metrics.py::test_totals_statuses_tokens_and_cost":
        _TASK_USAGE,
    "tests/server/r4_contract/test_outcome_metrics.py::test_window_and_isolation": _TASK_USAGE,
    "tests/server/r4_contract/test_outcome_metrics.py::"
    "test_csv_export_matches_page_and_hides_bodies": _TASK_USAGE,
    "tests/server/reminders/test_contract.py::test_crud_and_fire_audit_exactly_once_no_content":
        _LEGACY_AUDIT.format(store="reminder_store"),
    "tests/server/reminders/test_contract.py::test_audit_failure_rolls_back_domain_mutation":
        _FAULT_INJECTION.format(attr="_append_reminder_audit", store="reminder_store"),
    "tests/server/work_tasks/test_execution_budget.py::"
    "test_unknown_usage_keeps_full_reservation_across_attempt": _TASK_USAGE,
    "tests/server/work_tasks/test_execution_budget.py::"
    "test_settlement_atomic_once_and_original_usage_day": _TASK_USAGE,
    "tests/server/work_tasks/test_execution_budget.py::"
    "test_tenant_limit_counts_unknown_other_employee": _TASK_USAGE,
    "tests/server/work_tasks/test_execution_budget.py::"
    "test_standalone_grant_budget_is_shared_by_multiple_tasks": _TASK_USAGE,
    "tests/server/work_tasks/test_execution_budget.py::"
    "test_each_model_request_has_text_limits_and_independent_usage": _TASK_USAGE,
    "tests/server/workspace/test_contract.py::test_links_settings_messages_and_minimal_audit":
        _LEGACY_AUDIT.format(store="workspace_store"),
    "tests/server/workspace/test_contract.py::test_audit_failure_rolls_back_metadata_and_idempotency":
        _FAULT_INJECTION.format(attr="workspace_store._audit", store="workspace_store"),
    "tests/server/workspace/test_contract.py::"
    "test_proposal_audit_failure_rolls_back_decision_and_creation":
        _FAULT_INJECTION.format(attr="workspace_store._audit", store="workspace_store"),
    "tests/server/workspace/test_notification_current.py::"
    "test_management_reminder_and_followup_roll_back_on_audit_failure":
        _FAULT_INJECTION.format(attr="_append_reminder_audit", store="reminder_store"),
}
"""在 SQLite 参数下跳过的用例：键是去掉参数部分的用例 id（``<文件>::<函数>``），值是原因。"""


def skip_reason(nodeid: str) -> str | None:
    """这条用例（完整 id，可带参数部分）在 SQLite 参数下要不要跳过；要跳过时交回原因。"""
    return SKIPPED.get(nodeid.split("[", 1)[0])


@asynccontextmanager
async def _sqlite(request: pytest.FixtureRequest) -> AsyncIterator[StorePair]:
    """临时目录里的 SQLite 控制面与绑在它 B 层上的内存身份存储；退出时关库。

    跳过表里的用例在开库之前就跳过，原因写进跳过信息。
    """
    reason = skip_reason(request.node.nodeid)
    if reason is not None:
        pytest.skip(f"[sqlite] {reason}")
    factory: pytest.TempPathFactory = request.getfixturevalue("tmp_path_factory")
    control = await SqliteControlPlane.open(factory.mktemp("sqlite-plane") / "xuanpu.db")
    try:
        yield control, InMemoryIdentityStore(control.legacy)
    finally:
        await control.close()


register_store_fixture("sqlite", _sqlite)
