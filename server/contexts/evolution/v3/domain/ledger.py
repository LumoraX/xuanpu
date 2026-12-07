"""进化版本链不可变状态机（纯函数，无 IO；E1 设计稿第 5 节）。

管理每项自造本事在 ``evolution.release_ledger`` 中的版本演进：
- 批准提议：仅允许从 ``pending_owner`` 进入 ``approved``，旧活跃版本置为 ``retired``，新版本置为 ``active``；
- 拒绝提议：仅允许从 ``pending_owner`` 进入 ``rejected``；
- 一键回退：将当前 ``active`` 版本置为 ``retired``，切回 ``previous_version``（且仅退一步，无上一版时抛
  ``ConflictError``，从未启用过抛 ``NotFoundError``）。
"""

from __future__ import annotations

from dataclasses import dataclass
from typing import TYPE_CHECKING, Literal

from server.kernel.errors import ConflictError, NotFoundError

if TYPE_CHECKING:
    from collections.abc import Sequence
    from datetime import datetime

    from server.contexts.evolution.api import CapabilityKind, CapabilityProposal, ProposalId
    from spec.plugin import IsolationLevel, PluginPermissions

LedgerState = Literal["active", "retired", "revoked"]


@dataclass(frozen=True)
class ReleaseLedgerEntry:
    """``evolution.release_ledger`` 中的一条不可变版本链记录。"""

    release_id: str
    plugin_id: str
    version: str
    kind: CapabilityKind
    isolation: IsolationLevel
    proposal_id: ProposalId
    previous_version: str | None
    previous_release_id: str | None
    state: LedgerState
    permissions: PluginPermissions
    installed_at: datetime
    retired_at: datetime | None = None


def ensure_pending_proposal(proposal: CapabilityProposal | None, proposal_id: ProposalId) -> CapabilityProposal:
    """核验提议存在且处于 ``pending_owner`` 状态；否则抛 ``NotFoundError`` 或 ``ConflictError``。"""
    if proposal is None:
        raise NotFoundError(f"没有提议 {proposal_id}")
    if proposal.state != "pending_owner":
        raise ConflictError(f"提议 {proposal_id} 已经定过了")
    return proposal


def active_ledger_entry(entries: Sequence[ReleaseLedgerEntry]) -> ReleaseLedgerEntry | None:
    """从同一本事的版本链里找出当前 ``active`` 的记录；没有则返回 ``None``。"""
    for entry in reversed(entries):
        if entry.state == "active":
            return entry
    return None


def plan_rollback(
    plugin_id: str,
    entries: Sequence[ReleaseLedgerEntry],
) -> tuple[ReleaseLedgerEntry, ReleaseLedgerEntry]:
    """校验并规划回退：返回 ``(当前活跃记录, 上一版目标记录)``。

    从未启用过抛 ``NotFoundError``；没有上一版可退抛 ``ConflictError``。
    """
    current = active_ledger_entry(entries)
    if current is None:
        raise NotFoundError(f"没有启用过 {plugin_id}")
    if current.previous_version is None or current.previous_release_id is None:
        raise ConflictError(f"{plugin_id} 没有上一版可退")
    target = next((e for e in entries if e.release_id == current.previous_release_id), None)
    if target is None:
        raise ConflictError(f"{plugin_id} 找不到上一版账本记录 {current.previous_release_id}")
    return current, target
