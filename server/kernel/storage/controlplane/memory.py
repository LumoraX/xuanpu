"""控制面存储的内存实现：用于测试与单机试用。进程退出即丢失。"""

from __future__ import annotations

import asyncio
from dataclasses import replace
from typing import TYPE_CHECKING, Any

from server.contexts.agenda.reminders.memory import InMemoryReminderStore
from server.contexts.agenda.workspace.memory import InMemoryWorkspaceStore
from server.kernel.errors import ConflictError, NotFoundError, SessionBusyError
from server.kernel.gate.receipt_store import MemoryReceiptStore
from server.kernel.storage.controlplane.models import (
    AuditQuery,
    AuditRecord,
    PackageVersionRecord,
    SecretRecord,
    SessionRecord,
    UsageRecord,
)

if TYPE_CHECKING:
    from collections.abc import Callable, Sequence

    from server.kernel.owner.tenancy import ApiKeyRecord, Tenant

SUB_STORES = (
    "coordination_store", "connection_store", "workspace_store", "reminder_store",
    "operation_receipts", "trace_store", "memory_store", "context_store", "knowledge_store",
    "people_store", "google_contacts_store", "binding_store", "dispatch_store", "wake_store",
    "group_store", "group_message_store", "task_board_store", "transcript_store",
    "trace_artifact_store", "release_store", "plugin_collection_store",
)
"""控制面协议里的 21 个子存储（``erase_tenant`` 逐个清理）。"""


class InMemoryControlPlane:
    """内存里的控制面存储。

    所有写操作在一把锁里完成；方法内部没有让出点，所以读操作不需要加锁。
    """

    def __init__(self) -> None:
        """从空状态开始。"""
        self._lock = asyncio.Lock()
        self.operation_receipts = MemoryReceiptStore(
            lambda tenant, session: self._sessions.get((tenant, session)),
            self._append_reminder_audit,
        )
        from server.contexts.connections.memory import InMemoryConnectionStore

        self.connection_store = InMemoryConnectionStore(self._append_workspace_audit)
        from server.contexts.organization.coordination.memory import InMemoryCoordinationStore

        self.coordination_store = InMemoryCoordinationStore(self, audit=self._append_workspace_audit)
        self.workspace_store = InMemoryWorkspaceStore(self._append_workspace_audit)
        from server.kernel.telemetry.tracing.memory import MemorySpanStore

        self.trace_store = MemorySpanStore()
        from server.contexts.steward.butler.memory import MemoryDispatchStore

        self.dispatch_store = MemoryDispatchStore()
        from server.contexts.workshop.capabilities.bindings import MemoryBindingStore

        self.binding_store = MemoryBindingStore()
        from server.contexts.memory.knowledge.store import MemoryKnowledgeStore

        self.knowledge_store = MemoryKnowledgeStore()
        from server.contexts.memory.people.memory import MemoryPeopleStore

        self.people_store = MemoryPeopleStore(self._append_workspace_audit)
        from server.contexts.memory.people.google_store import MemoryGoogleContactsStore

        self.google_contacts_store = MemoryGoogleContactsStore(self._append_workspace_audit)
        from server.contexts.memory.knowledge.memory import MemoryMemoryStore

        self.memory_store = MemoryMemoryStore()
        from server.contexts.memory.knowledge.context_store import MemoryContextStore

        self.context_store = MemoryContextStore()
        from server.contexts.steward.butler.wake_store import MemoryWakeStore

        self.wake_store = MemoryWakeStore()
        from server.contexts.steward.butler.groups.memory import MemoryGroupStore

        self.group_store = MemoryGroupStore()
        from server.contexts.steward.butler.groups.messages import MemoryMessageStore

        self.group_message_store = MemoryMessageStore()
        from server.contexts.steward.butler.task_board import MemoryTaskBoardStore

        self.task_board_store = MemoryTaskBoardStore()
        from server.kernel.telemetry.transcripts.store import MemoryTranscriptIndexStore

        self.transcript_store = MemoryTranscriptIndexStore()
        from server.contexts.vault.artifacts.store import MemoryTraceArtifactStore

        self.trace_artifact_store = MemoryTraceArtifactStore()
        from server.contexts.evolution.forge.releases import MemoryReleaseNodeStore

        self.release_store = MemoryReleaseNodeStore()
        from server.kernel.plugins.collection_backend import MemoryPluginCollectionBackend

        self.plugin_collection_store = MemoryPluginCollectionBackend()
        self.reminder_store = InMemoryReminderStore(
            lambda tenant_id: (
                tenant_id in self._tenants and self._tenants[tenant_id].status == "active"
            ),
            audit=lambda record: self._append_reminder_audit(record),
            workspace=self.workspace_store,
        )
        self._tenants: dict[str, Tenant] = {}
        self._keys: dict[str, ApiKeyRecord] = {}
        self._packages: dict[tuple[str, str, str], PackageVersionRecord] = {}
        self._active: dict[tuple[str, str], str] = {}
        self._secrets: dict[tuple[str, str], SecretRecord] = {}
        self._sessions: dict[tuple[str, str], SessionRecord] = {}
        self._usage: dict[tuple[str, str], UsageRecord] = {}
        self._audit: list[AuditRecord] = []
        self._audit_keys: set[tuple[str, str, int]] = set()
        self._audit_seq = 0
        """审计号计数器：删掉某租户的审计后，后来的审计号也不会与留下的重复。"""
        self._tenant_holders: list[Callable[[str], bool]] = []

    # --- 租户与凭据 ---

    async def create_tenant(self, tenant: Tenant) -> None:
        """新建租户。"""
        async with self._lock:
            if tenant.tenant_id in self._tenants:
                raise ConflictError(f"租户 {tenant.tenant_id!r} 已存在")
            self._tenants[tenant.tenant_id] = tenant

    async def get_tenant(self, tenant_id: str) -> Tenant | None:
        """按标识取租户。"""
        return self._tenants.get(tenant_id)

    async def list_tenants(self) -> list[Tenant]:
        """列出全部租户。"""
        return sorted(self._tenants.values(), key=lambda tenant: tenant.tenant_id)

    async def update_tenant(self, tenant: Tenant) -> None:
        """整体替换租户记录。"""
        async with self._lock:
            if tenant.tenant_id not in self._tenants:
                raise NotFoundError(f"租户 {tenant.tenant_id!r} 不存在")
            self._tenants[tenant.tenant_id] = tenant

    def bind_tenant_holder(self, holds: Callable[[str], bool]) -> None:
        """登记一个「还持有某租户数据」的查询（内存身份存储装配时登记），对应 Postgres 指向租户行的外键。"""
        self._tenant_holders.append(holds)

    def holds_user_data(self, tenant_id: str) -> bool:
        """21 个子存储里还有没有这个租户的数据（都按员工存，对应 Postgres 里引用员工行的外键）。

        内存身份存储删员工前问它：还有就拒绝，先调 ``erase_tenant_data``。
        """
        return any(getattr(self, name).holds_tenant(tenant_id) for name in SUB_STORES)

    async def erase_tenant_data(self, tenant_id: str) -> None:
        """删掉一个租户在本存储与 21 个子存储里除租户行以外的全部数据。"""
        for name in SUB_STORES:
            await getattr(self, name).erase_tenant(tenant_id)
        async with self._lock:
            tables: tuple[dict[Any, Any], ...] = (self._packages, self._active, self._secrets,
                                                  self._sessions, self._usage)
            for table in tables:
                for key in [k for k in table if k[0] == tenant_id]:
                    del table[key]
            for key_id in [k for k, r in self._keys.items() if r.tenant_id == tenant_id]:
                del self._keys[key_id]
            self._audit[:] = [r for r in self._audit if r.tenant_id != tenant_id]
            self._audit_keys -= {k for k in self._audit_keys if k[0] == tenant_id}

    async def erase_tenant(self, tenant_id: str) -> None:
        """``erase_tenant_data`` 之后删租户行；身份存储里还有这个租户的数据时抛 ``ConflictError``。"""
        if any(holds(tenant_id) for holds in self._tenant_holders):
            raise ConflictError(f"身份存储里还有租户 {tenant_id!r} 的数据：先删它们，再删租户")
        await self.erase_tenant_data(tenant_id)
        async with self._lock:
            self._tenants.pop(tenant_id, None)

    async def create_api_key(self, record: ApiKeyRecord) -> None:
        """登记一把 API key。"""
        async with self._lock:
            if record.key_id in self._keys:
                raise ConflictError("API key 标识冲突")
            self._keys[record.key_id] = record

    async def get_api_key(self, key_id: str) -> ApiKeyRecord | None:
        """按标识取 API key。"""
        return self._keys.get(key_id)

    async def list_api_keys(self, tenant_id: str) -> list[ApiKeyRecord]:
        """列出租户的 API key。"""
        found = [record for record in self._keys.values() if record.tenant_id == tenant_id]
        return sorted(found, key=lambda record: (record.created_at, record.key_id))

    async def revoke_api_key(self, tenant_id: str, key_id: str, *, at: float) -> bool:
        """吊销 API key。"""
        async with self._lock:
            record = self._keys.get(key_id)
            if record is None or record.tenant_id != tenant_id or not record.active:
                return False
            self._keys[key_id] = replace(record, revoked_at=at)
            return True

    # --- 业务包 ---

    async def add_package_version(self, record: PackageVersionRecord) -> None:
        """登记一个已发布版本。"""
        key = (record.tenant_id, record.name, record.version)
        async with self._lock:
            if key in self._packages:
                raise ConflictError(f"业务包 {record.name} 的版本 {record.version} 已发布")
            self._packages[key] = record

    async def get_package_version(
        self, tenant_id: str, name: str, version: str
    ) -> PackageVersionRecord | None:
        """取某个版本。"""
        return self._packages.get((tenant_id, name, version))

    async def list_package_versions(
        self, tenant_id: str, name: str | None = None
    ) -> list[PackageVersionRecord]:
        """列出已发布版本。"""
        found = [
            record
            for record in self._packages.values()
            if record.tenant_id == tenant_id and (name is None or record.name == name)
        ]
        return sorted(found, key=lambda record: (record.published_at, record.name, record.version))

    async def set_active_version(
        self, tenant_id: str, name: str, version: str, *, at: float
    ) -> None:
        """设置生效版本。"""
        async with self._lock:
            if (tenant_id, name, version) not in self._packages:
                raise NotFoundError(f"业务包 {name} 没有版本 {version}")
            self._active[(tenant_id, name)] = version

    async def get_active_version(self, tenant_id: str, name: str) -> str | None:
        """取生效版本号。"""
        return self._active.get((tenant_id, name))

    # --- 密钥 ---

    async def put_secret(self, record: SecretRecord) -> None:
        """写入或覆盖一条密钥。"""
        async with self._lock:
            self._secrets[(record.tenant_id, record.name)] = record

    async def get_secret(self, tenant_id: str, name: str) -> SecretRecord | None:
        """取一条密钥。"""
        return self._secrets.get((tenant_id, name))

    async def list_secret_names(self, tenant_id: str) -> list[str]:
        """列出密钥名。"""
        return sorted(name for owner, name in self._secrets if owner == tenant_id)

    async def delete_secret(self, tenant_id: str, name: str) -> bool:
        """删除一条密钥。"""
        async with self._lock:
            return self._secrets.pop((tenant_id, name), None) is not None

    # --- 会话 ---

    async def create_session(self, record: SessionRecord) -> None:
        """新建会话。"""
        key = (record.tenant_id, record.session_id)
        async with self._lock:
            if key in self._sessions:
                raise ConflictError("会话标识冲突")
            self._sessions[key] = record

    async def get_session(self, tenant_id: str, session_id: str) -> SessionRecord | None:
        """取会话。"""
        return self._sessions.get((tenant_id, session_id))

    async def list_sessions(
        self,
        tenant_id: str,
        *,
        status: str | None = None,
        created_by: str | None = None,
        limit: int = 50,
        user_id: str | None = None,
    ) -> list[SessionRecord]:
        """列出会话。"""
        found = [
            record
            for record in self._sessions.values()
            if record.tenant_id == tenant_id
            and (status is None or record.status == status)
            and (created_by is None or record.created_by == created_by)
            and (user_id is None or record.user_id == user_id)
        ]
        found.sort(key=lambda record: (record.updated_at, record.session_id), reverse=True)
        return found[:limit]

    async def scan_user_sessions(
        self,
        tenant_id: str,
        user_id: str,
        after_id: str | None = None,
        limit: int = 5,
    ) -> list[SessionRecord]:
        """固定租户和所属员工，活动时间变化不会打乱后台续扫游标。"""
        if type(limit) is not int or not 1 <= limit <= 100:
            raise ValueError("会话扫描分页数量须为1至100")
        if (
            not isinstance(tenant_id, str)
            or not tenant_id
            or not isinstance(user_id, str)
            or not user_id
        ):
            raise ValueError("会话扫描必须指定租户和员工")
        found = [
            record
            for record in self._sessions.values()
            if record.tenant_id == tenant_id
            and record.user_id == user_id
            and (after_id is None or record.session_id > after_id)
        ]
        return sorted(found, key=lambda record: record.session_id)[:limit]

    async def count_active_sessions(self, tenant_id: str) -> int:
        """租户当前的活动会话数。"""
        return sum(
            1
            for record in self._sessions.values()
            if record.tenant_id == tenant_id and record.status == "active"
        )

    def _require_session(self, tenant_id: str, session_id: str) -> SessionRecord:
        """取会话，不存在则报错。调用方须持有锁。"""
        record = self._sessions.get((tenant_id, session_id))
        if record is None:
            raise NotFoundError(f"会话 {session_id!r} 不存在")
        return record

    async def update_session(
        self,
        tenant_id: str,
        session_id: str,
        *,
        at: float,
        thread_id: str | None = None,
        status: str | None = None,
    ) -> SessionRecord:
        """更新会话。"""
        async with self._lock:
            record = self._require_session(tenant_id, session_id)
            updated = replace(
                record,
                updated_at=at,
                thread_id=thread_id if thread_id is not None else record.thread_id,
                status=status if status is not None else record.status,  # type: ignore[arg-type]
            )
            self._sessions[(tenant_id, session_id)] = updated
            return updated

    async def acquire_lease(
        self, tenant_id: str, session_id: str, *, owner: str, now: float, ttl_seconds: float
    ) -> SessionRecord:
        """取得或续期持有权。"""
        async with self._lock:
            record = self._require_session(tenant_id, session_id)
            if record.held_elsewhere(owner, now):
                assert record.owner is not None
                raise SessionBusyError(
                    f"会话 {session_id!r} 正由另一个实例持有", owner=record.owner
                )
            updated = replace(record, owner=owner, lease_expires_at=now + ttl_seconds)
            self._sessions[(tenant_id, session_id)] = updated
            return updated

    async def release_lease(self, tenant_id: str, session_id: str, *, owner: str) -> bool:
        """放弃持有权。"""
        async with self._lock:
            record = self._sessions.get((tenant_id, session_id))
            if record is None or record.owner != owner:
                return False
            self._sessions[(tenant_id, session_id)] = replace(
                record, owner=None, lease_expires_at=0.0
            )
            return True

    # --- 用量 ---

    async def add_usage(
        self,
        tenant_id: str,
        day: str,
        *,
        input_tokens: int,
        output_tokens: int,
        total_tokens: int,
        turns: int,
    ) -> UsageRecord:
        """累加用量。"""
        async with self._lock:
            current = self._usage.get((tenant_id, day), UsageRecord(tenant_id, day))
            updated = UsageRecord(
                tenant_id=tenant_id,
                day=day,
                input_tokens=current.input_tokens + input_tokens,
                output_tokens=current.output_tokens + output_tokens,
                total_tokens=current.total_tokens + total_tokens,
                turns=current.turns + turns,
            )
            self._usage[(tenant_id, day)] = updated
            return updated

    async def get_usage(self, tenant_id: str, day: str) -> UsageRecord:
        """取某一天的用量。"""
        return self._usage.get((tenant_id, day), UsageRecord(tenant_id, day))

    async def list_usage(self, tenant_id: str, *, since: str, until: str) -> list[UsageRecord]:
        """列出一段日期内的用量。"""
        found = [
            record
            for (owner, day), record in self._usage.items()
            if owner == tenant_id and since <= day <= until
        ]
        return sorted(found, key=lambda record: record.day)

    # --- 审计 ---

    def _append_workspace_audit(self, records: list[AuditRecord]) -> None:
        """批量同步提交工作台审计，无让出点和部分追加。"""
        added = [
            replace(record, audit_id=self._audit_seq + i + 1) for i, record in enumerate(records)
        ]
        self._audit_seq += len(added)
        self._audit.extend(added)

    def _append_reminder_audit(self, record: AuditRecord) -> None:
        """提醒无让出事务同步追加审计，失败先于领域状态提交。"""
        self._audit_seq += 1
        self._audit.append(replace(record, audit_id=self._audit_seq))

    async def append_audit(self, records: Sequence[AuditRecord]) -> int:
        """追加审计记录。"""
        written = 0
        async with self._lock:
            for record in records:
                if record.stream is not None and record.seq is not None:
                    key = (record.tenant_id, record.stream, record.seq)
                    if key in self._audit_keys:
                        continue
                    self._audit_keys.add(key)
                self._audit_seq += 1
                self._audit.append(replace(record, audit_id=self._audit_seq))
                written += 1
        return written

    async def query_audit(self, tenant_id: str, query: AuditQuery) -> list[AuditRecord]:
        """查询审计记录。"""
        found = [
            record
            for record in self._audit
            if record.tenant_id == tenant_id
            and record.audit_id > query.after_id
            and query.matches(record)
        ]
        return found[: query.limit]


__all__ = ["InMemoryControlPlane"]
