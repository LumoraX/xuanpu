"""试点旧租户迁成组织玄圃的前后计数与摘要对账报告（O3）。"""

from __future__ import annotations

import hashlib
import json
from dataclasses import dataclass
from typing import TYPE_CHECKING, Any, Literal

if TYPE_CHECKING:
    from collections.abc import Iterable
    from datetime import datetime


def digest_ids(ids: Iterable[str]) -> str:
    """对一组稳定标识符排序后计算 SHA-256 十六进制摘要，供迁移前后逐项核对。"""
    raw = json.dumps(sorted(str(item) for item in ids), ensure_ascii=False, separators=(",", ":"))
    return hashlib.sha256(raw.encode("utf-8")).hexdigest()


@dataclass(frozen=True)
class ReconciliationItem:
    """单类对象的迁移对账结果。"""

    category: str
    source_count: int
    migrated_count: int
    source_digest: str
    migrated_digest: str

    @property
    def diff(self) -> int:
        """源数量与迁入数量的差值（绝对值）。"""
        return abs(self.source_count - self.migrated_count)

    def to_dict(self) -> dict[str, Any]:
        """转为可序列化字典。"""
        return {
            "category": self.category,
            "source_count": self.source_count,
            "migrated_count": self.migrated_count,
            "diff": self.diff,
            "source_digest": self.source_digest,
            "migrated_digest": self.migrated_digest,
        }


@dataclass(frozen=True)
class TenantMigrationResult:
    """单个旧租户的迁移与对账结果。"""

    tenant_id: str
    tenant_name: str
    org_owner_id: str | None
    admin_user_id: str | None
    admin_owner_id: str | None
    admin_candidates: tuple[dict[str, str], ...]
    requires_admin_choice: bool
    dry_run: bool
    already_migrated: bool
    items: tuple[ReconciliationItem, ...]
    warnings: tuple[str, ...] = ()

    @property
    def diff_count(self) -> int:
        """全部类别的计数差异总和；为 0 才算对账通过。"""
        return sum(item.diff for item in self.items)

    def to_dict(self) -> dict[str, Any]:
        """转为 JSON 报告字典。"""
        return {
            "tenant_id": self.tenant_id,
            "tenant_name": self.tenant_name,
            "org_owner_id": self.org_owner_id,
            "admin_user_id": self.admin_user_id,
            "admin_owner_id": self.admin_owner_id,
            "admin_candidates": [dict(c) for c in self.admin_candidates],
            "requires_admin_choice": self.requires_admin_choice,
            "dry_run": self.dry_run,
            "already_migrated": self.already_migrated,
            "diff_count": self.diff_count,
            "items": [item.to_dict() for item in self.items],
            "warnings": list(self.warnings),
        }


@dataclass(frozen=True)
class MigrationReport:
    """整次迁移的对账汇总报告。"""

    mode: Literal["dry_run", "apply"]
    generated_at: datetime
    tenants: tuple[TenantMigrationResult, ...]

    @property
    def total_diff(self) -> int:
        """全部租户差异总数。"""
        return sum(t.diff_count for t in self.tenants)

    @property
    def ok(self) -> bool:
        """全部租户差异为 0 且无需人工再挑唯一管理员时为真。"""
        return self.total_diff == 0 and not any(t.requires_admin_choice for t in self.tenants)

    def to_dict(self) -> dict[str, Any]:
        """转为 JSON 字典。"""
        return {
            "mode": self.mode,
            "generated_at": self.generated_at.isoformat(),
            "ok": self.ok,
            "total_diff": self.total_diff,
            "tenants": [t.to_dict() for t in self.tenants],
        }


__all__ = [
    "MigrationReport",
    "ReconciliationItem",
    "TenantMigrationResult",
    "digest_ids",
]
