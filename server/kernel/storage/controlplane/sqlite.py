"""控制面存储的 SQLite 实现：单人自托管用，不需要 Postgres（L2 设计稿第 5.1 节）。

分两层：

- **A 层**（内核自己的部分）：租户与凭据、业务包、密钥、会话与租约、用量、留痕，加上四个内核子存储
  （审批回执、执行追踪、转写索引、插件集合：``sqlite_receipts`` 等），真的落在 SQLite
  （``sqlite_tables``、``sqlite_audit``；表由迁移集合 ``selfhost`` 建出），与核心存储共用一个库文件。
- **B 层**（上下文的 17 个子存储，``LEGACY_SUB_STORES``）：旧 ``/v1`` 功能的存储，用内嵌的内存控制面
  ``legacy`` 上的内存实现，**不跨重启**。在内核里给它们写 SQLite 实现要新增 ``kernel`` 对 ``contexts``
  的依赖，而它们本来就要随各上下文迁到文档存储后退场。为了不让 B 层悄悄丢数据：打开时打一行警告，
  每次调用计数（``legacy_calls``，第一版端到端验收要求为 0），旧功能在配置里打开时启动直接失败
  （见 ``backends/sqlite.py``）。

B 层的内存子存储要查租户是否存在、是否 active，所以租户写进 SQLite 后同步镜像进 ``legacy``，打开时
把库里的全部租户镜像进去。身份存储（内存实现）绑在 ``legacy`` 上：注销时它还有数据，``legacy`` 的
``erase_tenant`` 先抛 ``ConflictError``，SQLite 里什么都没删。
"""

from __future__ import annotations

import functools
import inspect
import logging
from collections import Counter
from contextlib import contextmanager
from contextvars import ContextVar
from typing import TYPE_CHECKING, Any, ClassVar

from server.kernel.storage.controlplane.memory import InMemoryControlPlane
from server.kernel.storage.controlplane.sqlite_audit import SqliteAuditStore
from server.kernel.storage.controlplane.sqlite_plugin_collections import (
    SqlitePluginCollectionBackend,
)
from server.kernel.storage.controlplane.sqlite_receipts import SqliteReceiptStore
from server.kernel.storage.controlplane.sqlite_spans import SqliteSpanStore
from server.kernel.storage.controlplane.sqlite_tables import (
    A_LAYER_DATA_TABLES,
    TENANT_TABLE,
    SqliteTables,
    erase_tenant_rows,
)
from server.kernel.storage.controlplane.sqlite_transcripts import SqliteTranscriptIndexStore
from server.kernel.storage.sqlite.plane_db import open_plane_db

if TYPE_CHECKING:
    from collections.abc import Callable, Iterator, Sequence
    from pathlib import Path

    from server.kernel.owner.tenancy import ApiKeyRecord, Tenant
    from server.kernel.storage.controlplane.models import (
        AuditQuery,
        AuditRecord,
        PackageVersionRecord,
        SecretRecord,
        SessionRecord,
        UsageRecord,
    )
    from server.kernel.storage.controlplane.store import ControlPlaneStore
    from server.kernel.storage.sqlite.connection import SqliteDb

logger = logging.getLogger(__name__)

KERNEL_SUB_TABLES: tuple[str, ...] = (
    "xp_operation_receipt", "xp_trace_span", "xp_trace", "xp_transcript_index",
    "xp_plugin_collection",
)
"""内核子存储的表，按「先删引用别人的」排好：回执引用会话，所以排在 A 层数据表之前。"""

MIGRATION_SET = "selfhost"
"""建 A 层表的迁移集合（只有 SQLite 方言）。"""

LEGACY_SUB_STORES: tuple[str, ...] = (
    "coordination_store", "connection_store", "workspace_store", "reminder_store", "memory_store",
    "context_store", "knowledge_store", "people_store", "google_contacts_store", "binding_store",
    "dispatch_store", "wake_store", "group_store", "group_message_store", "task_board_store",
    "trace_artifact_store", "release_store",
)
"""B 层：上下文的 17 个子存储，SQLite 模式下是内存实现、不跨重启。"""

KERNEL_SUB_STORES: tuple[str, ...] = (
    "operation_receipts", "trace_store", "transcript_store", "plugin_collection_store",
)
"""内核自己的 4 个子存储（A 层的一部分）。"""

_UNCOUNTED_METHODS = frozenset({"holds_tenant", "erase_tenant"})
"""不计数的公开方法：``holds_tenant`` 是探查，``erase_tenant`` 是注销时的清理（另见 ``_housekeeping``）；
以 ``bind_`` 开头的装配方法也不计。"""

_COUNTERS_MARK = "_xp_sqlite_plane_counted"
"""装过计数包装的内存控制面带这个属性：同一个 ``legacy`` 不能给两个 SQLite 控制面用。"""

_housekeeping: ContextVar[bool] = ContextVar("xp_sqlite_plane_housekeeping", default=False)
"""为真时 B 层调用不计数：注销租户时清理 B 层是收拾，不是使用。"""


@contextmanager
def _not_counted() -> Iterator[None]:
    """在这段里调用 B 层不计数。"""
    token = _housekeeping.set(True)
    try:
        yield
    finally:
        _housekeeping.reset(token)


def _counted(counter: Counter[str], key: str, method: Callable[..., Any]) -> Callable[..., Any]:
    """把一个子存储方法包成「每调一次计一次」的版本；异步方法包成异步的，同步的包成同步的。"""
    if inspect.iscoroutinefunction(method):

        @functools.wraps(method)
        async def call_async(*args: Any, **kwargs: Any) -> Any:
            """计数后照原样调用。"""
            if not _housekeeping.get():
                counter[key] += 1
            return await method(*args, **kwargs)

        return call_async

    @functools.wraps(method)
    def call(*args: Any, **kwargs: Any) -> Any:
        """计数后照原样调用。"""
        if not _housekeeping.get():
            counter[key] += 1
        return method(*args, **kwargs)

    return call


def _is_counted(name: str, attribute: object) -> bool:
    """子存储类上的这个属性要不要计数：公开的方法（同步或异步），去掉探查与装配方法。"""
    if name.startswith("_") or name.startswith("bind_") or name in _UNCOUNTED_METHODS:
        return False
    return inspect.isroutine(attribute)


def install_call_counters(legacy: InMemoryControlPlane, counter: Counter[str]) -> None:
    """给 B 层 17 个子存储实例的数据方法装上计数包装。

    计数的是子存储类上**全部公开方法**，同步与异步都算（同步的如 ``transaction``、
    ``proactive_reminder_settings``、``profile_source``、``disable_user`` 也读写 B 层数据）；不计的只有
    ``bind_*``（装配）、``holds_tenant``（探查）与 ``erase_tenant``（注销清理）。异步方法包成异步的，
    同步方法包成同步的。包装写在实例属性上（覆盖类上的方法），所以 ``isinstance`` 不变，``legacy``
    自己与身份存储经同一个实例的调用也都计入。

    Raises:
        ValueError: 这个 ``legacy`` 已经装过（已给另一个 SQLite 控制面用过）：再装会重复计数。
    """
    if getattr(legacy, _COUNTERS_MARK, False):
        raise ValueError("这个内存控制面已经给另一个 SQLite 控制面用过：legacy 不能共用")
    setattr(legacy, _COUNTERS_MARK, True)
    for store_name in LEGACY_SUB_STORES:
        store = getattr(legacy, store_name)
        cls = type(store)
        for name in dir(cls):
            if _is_counted(name, getattr(cls, name)):
                setattr(store, name, _counted(counter, f"{store_name}.{name}",
                                              getattr(store, name)))


class SqliteControlPlane:
    """SQLite 里的控制面存储；用 ``await SqliteControlPlane.open(path)`` 创建，用完 ``close()``。

    Attributes:
        legacy: 内嵌的内存控制面，B 层子存储与租户镜像在它上面。
        legacy_calls: B 层调用计数，键为 ``"<子存储名>.<方法名>"``。
    """

    LEGACY_SUB_STORES: ClassVar[tuple[str, ...]] = LEGACY_SUB_STORES
    KERNEL_SUB_STORES: ClassVar[tuple[str, ...]] = KERNEL_SUB_STORES

    def __init__(self, db: SqliteDb, legacy: InMemoryControlPlane) -> None:
        """组装 A 层读写与 B 层子存储；请用 ``open`` 而不是直接构造（它负责迁移与租户镜像）。"""
        self._db = db
        self.legacy = legacy
        self.legacy_calls: Counter[str] = Counter()
        self._tables = SqliteTables(db)
        self._audit = SqliteAuditStore(db)
        self._data_tables: tuple[str, ...] = (*KERNEL_SUB_TABLES, *A_LAYER_DATA_TABLES)
        """删一个租户时要清的表（不含租户表），按「先删引用别人的」排好。"""
        install_call_counters(legacy, self.legacy_calls)
        # B 层：上下文的子存储，内存实现、不跨重启
        self.coordination_store = legacy.coordination_store
        self.connection_store = legacy.connection_store
        self.workspace_store = legacy.workspace_store
        self.reminder_store = legacy.reminder_store
        self.memory_store = legacy.memory_store
        self.context_store = legacy.context_store
        self.knowledge_store = legacy.knowledge_store
        self.people_store = legacy.people_store
        self.google_contacts_store = legacy.google_contacts_store
        self.binding_store = legacy.binding_store
        self.dispatch_store = legacy.dispatch_store
        self.wake_store = legacy.wake_store
        self.group_store = legacy.group_store
        self.group_message_store = legacy.group_message_store
        self.task_board_store = legacy.task_board_store
        self.trace_artifact_store = legacy.trace_artifact_store
        self.release_store = legacy.release_store
        # 内核子存储：A 层的一部分，真的落在 SQLite（与 Postgres 版同语义，``is_shared`` 为真）
        self.operation_receipts = SqliteReceiptStore(db)
        self.trace_store = SqliteSpanStore(db)
        self.transcript_store = SqliteTranscriptIndexStore(db)
        self.plugin_collection_store = SqlitePluginCollectionBackend(db)

    @classmethod
    async def open(cls, path: Path, *,
                   legacy: InMemoryControlPlane | None = None) -> SqliteControlPlane:
        """打开（必要时新建）库文件，迁 ``selfhost`` 集合，把库里的租户镜像进 ``legacy``。

        ``legacy`` 不给就新建一个空的内存控制面。中途失败时关掉库连接再抛。
        """
        db = await open_plane_db(path, migration_sets=(MIGRATION_SET,))
        try:
            plane = cls(db, legacy if legacy is not None else InMemoryControlPlane())
            for tenant in await plane._tables.list_tenants():
                await plane._mirror(tenant)
        except BaseException:
            await db.close()
            raise
        logger.warning(
            "SQLite 控制面：这 %d 个旧子存储是内存实现，不跨重启：%s",
            len(LEGACY_SUB_STORES), ", ".join(LEGACY_SUB_STORES))
        return plane

    async def close(self) -> None:
        """关闭库连接。"""
        await self._db.close()

    async def _mirror(self, tenant: Tenant) -> None:
        """把租户记录同步进 ``legacy``（没有就建，有就整体替换）。"""
        if await self.legacy.get_tenant(tenant.tenant_id) is None:
            await self.legacy.create_tenant(tenant)
        else:
            await self.legacy.update_tenant(tenant)

    # --- 租户与凭据 ---

    async def create_tenant(self, tenant: Tenant) -> None:
        """新建租户（SQLite 提交后镜像进 ``legacy``）；标识已存在抛 ``ConflictError``。"""
        await self._tables.create_tenant(tenant)
        await self._mirror(tenant)

    async def get_tenant(self, tenant_id: str) -> Tenant | None:
        """按标识取租户。"""
        return await self._tables.get_tenant(tenant_id)

    async def list_tenants(self) -> list[Tenant]:
        """列出全部租户，按标识排序。"""
        return await self._tables.list_tenants()

    async def update_tenant(self, tenant: Tenant) -> None:
        """整体替换租户记录（SQLite 提交后镜像进 ``legacy``）；不存在抛 ``NotFoundError``。"""
        await self._tables.update_tenant(tenant)
        stored = await self._tables.get_tenant(tenant.tenant_id)
        if stored is None:
            return  # 提交后被并发删掉：没有可镜像的，legacy 里的由删除那一方清理
        await self._mirror(stored)

    async def erase_tenant_data(self, tenant_id: str) -> None:
        """先清 B 层（``legacy``），再在一个写事务里删 SQLite 里这个租户除租户行以外的全部行。"""
        with _not_counted():
            await self.legacy.erase_tenant_data(tenant_id)
        async with self._db.write() as tx:
            await erase_tenant_rows(tx, tenant_id, self._data_tables)

    async def erase_tenant(self, tenant_id: str) -> None:
        """删掉这个租户的全部数据与租户行。

        先 ``legacy.erase_tenant``：身份存储里还有这个租户的数据时它抛 ``ConflictError``，什么都没删。
        再在一个写事务里删 SQLite 里的行；这一步失败时把租户重新镜像回 ``legacy`` 后再抛。
        """
        tenant = await self._tables.get_tenant(tenant_id)
        with _not_counted():
            await self.legacy.erase_tenant(tenant_id)
        try:
            async with self._db.write() as tx:
                await erase_tenant_rows(tx, tenant_id, (*self._data_tables, TENANT_TABLE))
        except BaseException:
            if tenant is not None:
                await self._mirror(tenant)
            raise

    async def create_api_key(self, record: ApiKeyRecord) -> None:
        """登记一把 API key。"""
        await self._tables.create_api_key(record)

    async def get_api_key(self, key_id: str) -> ApiKeyRecord | None:
        """按标识取 API key。"""
        return await self._tables.get_api_key(key_id)

    async def list_api_keys(self, tenant_id: str) -> list[ApiKeyRecord]:
        """列出租户的 API key。"""
        return await self._tables.list_api_keys(tenant_id)

    async def revoke_api_key(self, tenant_id: str, key_id: str, *, at: float) -> bool:
        """吊销 API key。"""
        return await self._tables.revoke_api_key(tenant_id, key_id, at=at)

    # --- 业务包 ---

    async def add_package_version(self, record: PackageVersionRecord) -> None:
        """登记一个已发布版本。"""
        await self._tables.add_package_version(record)

    async def get_package_version(self, tenant_id: str, name: str,
                                  version: str) -> PackageVersionRecord | None:
        """取某个版本。"""
        return await self._tables.get_package_version(tenant_id, name, version)

    async def list_package_versions(self, tenant_id: str,
                                    name: str | None = None) -> list[PackageVersionRecord]:
        """列出已发布版本。"""
        return await self._tables.list_package_versions(tenant_id, name)

    async def set_active_version(self, tenant_id: str, name: str, version: str, *,
                                 at: float) -> None:
        """设置生效版本。"""
        await self._tables.set_active_version(tenant_id, name, version, at=at)

    async def get_active_version(self, tenant_id: str, name: str) -> str | None:
        """取生效版本号。"""
        return await self._tables.get_active_version(tenant_id, name)

    # --- 密钥 ---

    async def put_secret(self, record: SecretRecord) -> None:
        """写入或覆盖一条密钥。"""
        await self._tables.put_secret(record)

    async def get_secret(self, tenant_id: str, name: str) -> SecretRecord | None:
        """取一条密钥。"""
        return await self._tables.get_secret(tenant_id, name)

    async def list_secret_names(self, tenant_id: str) -> list[str]:
        """列出密钥名。"""
        return await self._tables.list_secret_names(tenant_id)

    async def delete_secret(self, tenant_id: str, name: str) -> bool:
        """删除一条密钥。"""
        return await self._tables.delete_secret(tenant_id, name)

    # --- 会话 ---

    async def create_session(self, record: SessionRecord) -> None:
        """新建会话。"""
        await self._tables.create_session(record)

    async def get_session(self, tenant_id: str, session_id: str) -> SessionRecord | None:
        """取会话。"""
        return await self._tables.get_session(tenant_id, session_id)

    async def list_sessions(self, tenant_id: str, *, status: str | None = None,
                            created_by: str | None = None, limit: int = 50,
                            user_id: str | None = None) -> list[SessionRecord]:
        """列出会话。"""
        return await self._tables.list_sessions(tenant_id, status=status, created_by=created_by,
                                                limit=limit, user_id=user_id)

    async def scan_user_sessions(self, tenant_id: str, user_id: str,
                                 after_id: str | None = None,
                                 limit: int = 5) -> list[SessionRecord]:
        """按会话标识升序有界扫描本人员工的会话。"""
        return await self._tables.scan_user_sessions(tenant_id, user_id, after_id, limit)

    async def count_active_sessions(self, tenant_id: str) -> int:
        """租户当前的活动会话数。"""
        return await self._tables.count_active_sessions(tenant_id)

    async def update_session(self, tenant_id: str, session_id: str, *, at: float,
                             thread_id: str | None = None,
                             status: str | None = None) -> SessionRecord:
        """更新会话。"""
        return await self._tables.update_session(tenant_id, session_id, at=at,
                                                 thread_id=thread_id, status=status)

    async def acquire_lease(self, tenant_id: str, session_id: str, *, owner: str, now: float,
                            ttl_seconds: float) -> SessionRecord:
        """取得或续期持有权。"""
        return await self._tables.acquire_lease(tenant_id, session_id, owner=owner, now=now,
                                                ttl_seconds=ttl_seconds)

    async def release_lease(self, tenant_id: str, session_id: str, *, owner: str) -> bool:
        """放弃持有权。"""
        return await self._tables.release_lease(tenant_id, session_id, owner=owner)

    # --- 用量 ---

    async def add_usage(self, tenant_id: str, day: str, *, input_tokens: int,
                        output_tokens: int, total_tokens: int, turns: int) -> UsageRecord:
        """累加用量。"""
        return await self._audit.add_usage(tenant_id, day, input_tokens=input_tokens,
                                           output_tokens=output_tokens,
                                           total_tokens=total_tokens, turns=turns)

    async def get_usage(self, tenant_id: str, day: str) -> UsageRecord:
        """取某一天的用量。"""
        return await self._audit.get_usage(tenant_id, day)

    async def list_usage(self, tenant_id: str, *, since: str, until: str) -> list[UsageRecord]:
        """列出一段日期内的用量。"""
        return await self._audit.list_usage(tenant_id, since=since, until=until)

    # --- 留痕 ---

    async def append_audit(self, records: Sequence[AuditRecord]) -> int:
        """追加留痕，返回实际写入的条数。"""
        return await self._audit.append_audit(records)

    async def query_audit(self, tenant_id: str, query: AuditQuery) -> list[AuditRecord]:
        """查询留痕，按标识升序。"""
        return await self._audit.query_audit(tenant_id, query)


if TYPE_CHECKING:

    def _conforms(plane: SqliteControlPlane) -> ControlPlaneStore:
        """静态检查：``SqliteControlPlane`` 满足 ``ControlPlaneStore`` 协议。"""
        return plane


__all__ = ["KERNEL_SUB_STORES", "LEGACY_SUB_STORES", "MIGRATION_SET", "SqliteControlPlane",
           "install_call_counters"]
