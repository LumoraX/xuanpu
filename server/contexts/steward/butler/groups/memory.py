"""编组记录的内存实现：单进程、一把锁，行为与 PostgreSQL 实现一致。"""

from __future__ import annotations

import asyncio
from typing import TYPE_CHECKING

from server.contexts.steward.butler.groups.store import bumped, check_owner, replay
from server.kernel.errors import ConflictError, NotFoundError

if TYPE_CHECKING:
    from server.contexts.steward.butler.groups.plan import GroupRecord
    from server.kernel.telemetry.tracing.models import TraceOwner


class MemoryGroupStore:
    """按 ``(租户, 编组)`` 存记录。"""

    def __init__(self) -> None:
        """空存储。"""
        self._records: dict[tuple[str, str], GroupRecord] = {}
        self._lock = asyncio.Lock()

    def holds_tenant(self, tenant_id: str) -> bool:
        """本存储里还有没有这个租户的数据（身份存储删员工前据此拒绝，对应 Postgres 的外键）。"""
        return (any(k[0] == tenant_id for k in self._records))

    async def erase_tenant(self, tenant_id: str) -> None:
        """删掉一个租户在本存储里的全部数据（注销影子租户时由内存控制面调用）。"""
        async with self._lock:
            for key1 in [k for k in self._records if k[0] == tenant_id]:
                del self._records[key1]

    async def create(self, owner: TraceOwner, record: GroupRecord) -> tuple[GroupRecord, bool]:
        """先查幂等再写入。"""
        check_owner(owner, record)
        async with self._lock:
            for existing in self._records.values():
                if (existing.tenant_id, existing.user_id, existing.request_id) == (
                        record.tenant_id, record.user_id, record.request_id):
                    return replay(existing, record), False
            if (record.tenant_id, record.group_id) in self._records:
                raise ConflictError("编组标识已被占用")
            self._records[(record.tenant_id, record.group_id)] = record
            return record, True

    async def get(self, owner: TraceOwner, group_id: str) -> GroupRecord:
        """他人的与不存在的一样 404。"""
        record = self._records.get((owner.tenant_id, group_id))
        if record is None or record.user_id != owner.user_id:
            raise NotFoundError("编组不存在")
        return record

    async def save(self, owner: TraceOwner, record: GroupRecord, *,
                   expected_version: int) -> GroupRecord:
        """版本相符才保存。"""
        check_owner(owner, record)
        async with self._lock:
            current = await self.get(owner, record.group_id)
            saved = bumped(record, current.version, expected_version)
            self._records[(owner.tenant_id, record.group_id)] = saved
            return saved

    async def find_by_request(self, owner: TraceOwner, request_id: str) -> GroupRecord | None:
        """本人按请求标识建过的编组。"""
        for record in self._records.values():
            if (record.tenant_id, record.user_id, record.request_id) == (
                    owner.tenant_id, owner.user_id, request_id):
                return record
        return None

    async def active(self, tenant_id: str, *, limit: int = 200) -> tuple[GroupRecord, ...]:
        """还没收口的编组。"""
        found = [r for r in self._records.values() if r.tenant_id == tenant_id and r.active]
        return tuple(sorted(found, key=lambda r: (r.created_at, r.group_id))[:limit])
