"""旧协调存储快照提取（从旧部门/岗位/审批策略/共享事项/在途交接生成确定性映射）。

保持纯读提取逻辑独立，便于单元测试并控制迁移器主模块的复杂度。
"""

from __future__ import annotations

import hashlib
from typing import Any

from server.contexts.organization.api import SeatId


def stable_seat_id(tenant_id: str, kind: str, legacy_id: str) -> SeatId:
    """按 ``(tenant_id, kind, legacy_id)`` 算出确定性席位号，保证重复迁移绝对幂等。"""
    h = hashlib.sha256(f"{tenant_id}\x00{kind}\x00{legacy_id}".encode()).hexdigest()[:20]
    return SeatId(f"seat_mig_{h}")


def _active_member_maps(org_state: Any) -> tuple[dict[str, str], dict[str, str]]:
    """收集各岗位与各部门的首位活跃成员映射。"""
    by_pos: dict[str, str] = {}
    by_unit: dict[str, str] = {}
    for mem in org_state.memberships.values():
        if mem.status != "active":
            continue
        if mem.position_id is not None and mem.position_id not in by_pos:
            by_pos[mem.position_id] = mem.user_id
        if mem.unit_id not in by_unit:
            by_unit[mem.unit_id] = mem.user_id
    return by_pos, by_unit


def _position_and_unit_seats(tenant_id: str, org_state: Any) -> list[dict[str, Any]]:
    """将旧组织下的活跃岗位与无岗位部门映射为标准席位规格。"""
    by_pos, by_unit = _active_member_maps(org_state)
    units_with_pos = {
        p.unit_id for p in org_state.positions.values() if p.status == "active"
    }
    seats: list[dict[str, Any]] = []
    for pos in sorted(org_state.positions.values(), key=lambda p: p.id):
        if pos.status != "active":
            continue
        unit = org_state.units.get(pos.unit_id)
        unit_name = unit.name if unit is not None else pos.unit_id
        seats.append({
            "seat_id": stable_seat_id(tenant_id, "position", pos.id),
            "legacy_id": pos.id,
            "name": f"{unit_name}-{pos.name}"[:120],
            "responsibility": f"承接原部门「{unit_name}」岗位「{pos.name}」职责"[:200],
            "holder_user_id": by_pos.get(pos.id) or by_unit.get(pos.unit_id),
            "is_approver": False,
            "permissions": ("organization.dispatch_seat",),
        })
    for unit in sorted(org_state.units.values(), key=lambda u: u.id):
        if unit.status != "active" or unit.id in units_with_pos:
            continue
        seats.append({
            "seat_id": stable_seat_id(tenant_id, "unit", unit.id),
            "legacy_id": unit.id,
            "name": unit.name[:120],
            "responsibility": f"承接原部门「{unit.name}」职责"[:200],
            "holder_user_id": by_unit.get(unit.id),
            "is_approver": False,
            "permissions": ("organization.dispatch_seat",),
        })
    return seats


def _policy_seats(tenant_id: str, collaboration: Any) -> list[dict[str, Any]]:
    """将旧协作审批制度映射为 ``is_approver=True`` 审批席位规格。"""
    seats: list[dict[str, Any]] = []
    for policy in sorted(collaboration.policies.values(), key=lambda p: p.id):
        if policy.status != "active":
            continue
        approver_uid = _first_policy_approver(policy)
        seats.append({
            "seat_id": stable_seat_id(tenant_id, "policy", policy.id),
            "legacy_id": policy.id,
            "name": f"审批-{policy.name}"[:120],
            "responsibility": f"承接原审批制度「{policy.name}」"[:200],
            "holder_user_id": approver_uid,
            "is_approver": True,
            "permissions": ("organization.approval",),
        })
    return seats


def _first_policy_approver(policy: Any) -> str | None:
    """从审批制度最新修订版本中取首位具名审批人。"""
    if not policy.revisions:
        return None
    for step in policy.revisions[-1].steps:
        if step.user_id is not None:
            return str(step.user_id)
    return None


def _extract_work_items(tx: Any) -> list[dict[str, Any]]:
    """提取旧共享事项与未终结的在途交接作为迁移交办源。"""
    works: list[dict[str, Any]] = [
        {
            "legacy_id": f"matter:{matter.id}",
            "brief": f"[迁移共享事项:{matter.id}] {matter.title}"[:200],
            "owner_user_id": matter.owner_id,
        }
        for matter in sorted(tx.shared.matters.values(), key=lambda m: m.id)
    ]
    for handoff in sorted(tx.collaboration.handoffs.values(), key=lambda h: h.id):
        if handoff.status in ("signed_off", "cancelled"):
            continue
        works.append({
            "legacy_id": f"handoff:{handoff.id}",
            "brief": f"[迁移在途交接:{handoff.id}] {handoff.title}"[:200],
            "owner_user_id": handoff.assignee_id or handoff.requester_id,
        })
    return works


def extract_coordination_snapshot(
    tenant_id: str,
    tx: Any,
) -> tuple[list[dict[str, Any]], list[dict[str, Any]]]:
    """在协调存储事务内提取席位规格与待迁工作事项。"""
    seats = _position_and_unit_seats(tenant_id, tx.organization)
    seats.extend(_policy_seats(tenant_id, tx.collaboration))
    works = _extract_work_items(tx)
    return seats, works


__all__ = ["extract_coordination_snapshot", "stable_seat_id"]
