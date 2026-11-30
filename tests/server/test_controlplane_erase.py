"""删影子租户：控制面 ``erase_tenant_data`` / ``erase_tenant``，身份与凭据存储的 ``erase_tenant``。

顺序（Postgres 上控制面表引用员工行、身份表引用租户行）：控制面删租户数据 → 身份存储（含凭据）
→ 控制面删租户行。内存版对 21 个子存储逐个经公开接口写满两个租户的数据，删一个之后整张对象图里
找不到它，另一个原样；Postgres 版每张带 tenant_id 的表都删干净。
"""

from __future__ import annotations

import dataclasses
import re
from datetime import UTC, datetime
from typing import TYPE_CHECKING, Any

import pytest

from server.contexts.evolution.forge.models import ReleaseNode
from server.contexts.memory.knowledge.context_store import KnowledgeContext
from server.contexts.memory.knowledge.memory import WorkMemory
from server.contexts.memory.knowledge.store import Chunk, KnowledgeSource, SourceRef
from server.contexts.memory.people.google_store import (
    GoogleAccountRecord,
    GoogleAttempt,
    GoogleContactLink,
)
from server.contexts.steward.butler.groups.messages import GroupMessage
from server.contexts.steward.butler.groups.plan import GroupPlan, GroupRecord
from server.contexts.steward.butler.models import ArtisanRef, DispatchRecord, dispatch_fingerprint
from server.contexts.steward.butler.task_board import TaskBoardRecord, TaskBoardStep
from server.contexts.steward.butler.wake_models import ButlerEvent, PendingItem
from server.contexts.vault.artifacts.store import TraceArtifactRecord
from server.contexts.workshop.capabilities.bindings import InvocationBinding
from server.kernel.errors import ConflictError
from server.kernel.owner.identity import InMemoryIdentityStore
from server.kernel.owner.identity.credential_models import AccountToken, LocalCredential
from server.kernel.owner.identity.models import UserRecord
from server.kernel.owner.identity.tables import (
    CREDENTIAL_TABLES,
    IDENTITY_ERASE_ORDER,
    IDENTITY_TABLES,
)
from server.kernel.storage.controlplane import InMemoryControlPlane
from server.kernel.storage.controlplane.memory import SUB_STORES
from server.kernel.storage.controlplane.postgres import PostgresControlPlane
from server.kernel.storage.controlplane.postgres_erase import delete_order
from server.kernel.telemetry.tracing.models import TraceOwner
from server.kernel.telemetry.transcripts.models import TranscriptIndexRecord
from tests.server.conftest import _migrated_schema
from tests.server.test_controlplane_contract import _populate_tenant

if TYPE_CHECKING:
    import asyncpg
    from taifeng_stores import SqlNamespace

    from server.kernel.owner.identity.store import IdentityStore
    from server.kernel.storage.controlplane.store import ControlPlaneStore

T0 = datetime(2026, 11, 14, 8, tzinfo=UTC)
USER = "u1"
GONE, KEEP = ("t-gone", "aaaaaaaaaaaa"), ("t-keep", "bbbbbbbbbbbb")


def _mentions(root: object, needle: str, *, deep: bool = True) -> list[str]:
    """在对象图里找等于 ``needle`` 的字符串，返回路径。

    进容器、dataclass、pydantic 模型；``deep`` 时也进 server 包里的其他对象（``deep=False`` 只进
    根对象自己的属性，不顺着引用跑到别的存储里）。
    """
    found: list[str] = []
    seen: set[int] = set()
    alive: list[Any] = []  # 留住走过的对象：临时的 model_dump 结果被回收后 id 会被复用

    def visit(value: Any, path: str) -> None:
        """深度优先走一遍。"""
        if isinstance(value, str):
            if value == needle:
                found.append(path)
            return
        if id(value) in seen:
            return
        seen.add(id(value))
        alive.append(value)
        if isinstance(value, dict):
            for key, item in value.items():
                visit(key, f"{path}[key]")
                visit(item, f"{path}[{key!r}]")
        elif isinstance(value, list | tuple | set | frozenset):
            for index, item in enumerate(value):
                visit(item, f"{path}[{index}]")
        elif dataclasses.is_dataclass(value) and not isinstance(value, type):
            for f in dataclasses.fields(value):
                visit(getattr(value, f.name), f"{path}.{f.name}")
        elif hasattr(value, "model_dump") and not isinstance(value, type):
            visit(value.model_dump(), f"{path}<model>")
        elif (value is root or deep) and type(value).__module__.startswith("server.") \
                and hasattr(value, "__dict__"):
            for name, item in vars(value).items():
                visit(item, f"{path}.{name}")

    visit(root, "root")
    return found


def _shape(paths: list[str]) -> list[str]:
    """路径去掉列表下标（删掉别的租户的条目后下标会挪），排序后便于比较。"""
    return sorted(re.sub(r"\[\d+\]", "[*]", path) for path in paths)


async def _noop() -> None:
    """身份复查：测试里总是通过。"""


async def _identity(identity: IdentityStore, tenant: str) -> None:
    """一名员工、一份凭据、一条设置链接。"""
    await identity.create_user(UserRecord(tenant_id=tenant, user_id=USER, display_name="甲",
                                          created_at=1.0))
    await identity.credentials.create_credential(
        LocalCredential(tenant_id=tenant, user_id=USER, username="jia", created_at=1.0))
    await identity.credentials.put_account_token(AccountToken(
        token_hash=f"hash-{tenant}", tenant_id=tenant, user_id=USER, purpose="setup",
        created_at=1.0, expires_at=9e9, issued_by="key:admin"))


async def _fill_agenda_and_connections(store: InMemoryControlPlane, tenant: str) -> None:
    """协调、连接、工作台、提醒、审批回执。"""
    from server.contexts.agenda.reminders.models import ReminderRecord

    async with store.coordination_store.transaction(tenant):
        pass
    async with store.connection_store.transaction(tenant):
        pass
    await store.connection_store.put_attempt(f"state-{tenant}",
                                             {"tenant_id": tenant, "expires_at": 9e9}, now=0.0)
    async with store.workspace_store.transaction(tenant, USER, _noop):
        pass
    await store.reminder_store.create(ReminderRecord(
        f"rem-{tenant}", tenant, USER, "提醒", 1100.0, "UTC", "once", ("inbox",), "active", 1,
        f"rem-{tenant}", 1000.0, 1000.0, "fp"), 1000.0)
    await store.operation_receipts.claim(tenant, "s1", {"call-1": "approve"}, at=1.0)


async def _fill_memory_contexts(store: InMemoryControlPlane, tenant: str) -> None:
    """记忆、问答上下文、知识来源、人物、Google 通讯录、能力绑定。"""
    await store.memory_store.put(WorkMemory(
        tenant_id=tenant, owner=USER, id="m1", lineage="m1", kind="user_assertion", text="喝茶",
        created_at=1.0, updated_at=1.0), expected_version=None)
    await store.context_store.put(KnowledgeContext(
        tenant_id=tenant, owner=USER, id="c1", request_id="r1", pins=(), created_at=1.0,
        updated_at=1.0), expected_version=None)
    await store.knowledge_store.add(KnowledgeSource(
        tenant_id=tenant, owner=USER, id="src1",
        ref=SourceRef(kind="workspace_file", item_id="i1", revision=1), title="材料",
        sha256="0" * 64, mime_type="text/plain", extractor="plain", chars=2, chunks=1,
        created_at=1.0, updated_at=1.0), [Chunk(source_id="src1", ordinal=0, text="材料")])
    async with store.people_store.transaction(tenant, USER, _noop):
        pass
    google = store.google_contacts_store
    await google.put_attempt(GoogleAttempt(f"g-{tenant}", tenant, USER, "c", "v", "/", 9e9),
                             now=0.0)
    await google.upsert_account(GoogleAccountRecord(
        tenant, USER, "sub", "a@example.com", "甲", "contacts", "r1", b"x", None, 9e9, None,
        1.0, None, 1.0))
    await google.upsert_links(tenant, USER, [GoogleContactLink("people/1", "p1", "e", 1.0)])
    await store.binding_store.put(InvocationBinding(
        tenant_id=tenant, kind="session", ref_id="s1", user_id=USER, user_epoch=1,
        capability_id="cap", capability_revision=1, package_name="support",
        package_version="1.0.0", package_digest="sha256:" + "0" * 64, entry="triage",
        installation_id="inst", installation_version=1, config_id="cfg", config_revision=1,
        config_digest="d", created_at=1.0))


async def _fill_butler(store: InMemoryControlPlane, tenant: str) -> None:
    """追踪、派工、唤醒、编组、会诊消息、任务板。"""
    owner = TraceOwner(tenant_id=tenant, user_id=USER)
    await store.trace_store.open_trace(owner, trace_id=f"trc-{tenant}", origin="user",
                                       title="t", at=T0)
    ref = ArtisanRef(package="support-desk", version="1.0.0", digest="ab" * 32, entry="ticket",
                     decision_ref="catalog:support-desk@1.0.0")
    await store.dispatch_store.create(owner, DispatchRecord(
        dispatch_id="dsp_1", tenant_id=tenant, user_id=USER, request_id="req", trace_id="trc",
        artisan=ref, host="session", instruction="做", created_at=T0, updated_at=T0,
        input_fingerprint=dispatch_fingerprint(trace_id="trc", artisan=ref, instruction="做",
                                               materials=())),
        max_per_trace=2, max_active_traces=2)
    await store.wake_store.emit(ButlerEvent(event_id=f"bev-{tenant}", tenant_id=tenant,
                                            user_id=USER, dispatch_id="dsp_1", key="k",
                                            kind="finished", created_at=T0))
    await store.wake_store.open_pending(PendingItem(
        pending_id="pnd_1", tenant_id=tenant, user_id=USER, dispatch_id="dsp_1", source_key="k",
        kind="question", question="编号？", host="session", host_ref="ses_1", created_at=T0,
        updated_at=T0))
    plan = GroupPlan.model_validate({"title": "会诊", "steps": [{"mode": "consult", "members": [
        {"package": "support-desk", "entry": "triage", "brief": "怎么办"}]}]})
    await store.group_store.create(owner, GroupRecord(
        group_id="grp_1", tenant_id=tenant, user_id=USER, request_id="r", trace_id="trc",
        input_fingerprint="0" * 64, plan=plan, created_at=T0, updated_at=T0))
    await store.group_message_store.append(owner, GroupMessage(
        group_id="grp_1", tenant_id=tenant, user_id=USER, key="pub:a", author="member", step=0,
        member=0, text="甲", created_at=T0))
    await store.task_board_store.upsert(owner, TaskBoardRecord(
        board_id="brd_1", tenant_id=tenant, user_id=USER, trace_id="trc", title="板", focus="f",
        status="active", steps=(TaskBoardStep(id="s1", title="一", status="in_progress"),),
        version=1, created_at=T0, updated_at=T0))


async def _fill_records(store: InMemoryControlPlane, tenant: str) -> None:
    """Transcript 索引、过程产物、发布节点、插件集合。"""
    await store.transcript_store.upsert(TranscriptIndexRecord(
        tenant_id=tenant, user_id=USER, trace_id="trc", span_id="sp_1", kind="butler",
        node_id="n", node_addr="http://127.0.0.1:8080", local_relpath="x/sp_1", status="failed",
        error_code="timeout", line_count=1, byte_size=1, created_at=T0))
    await store.trace_artifact_store.put(TraceArtifactRecord(
        artifact_id="art_1", tenant_id=tenant, user_id=USER, trace_id="trc", name="a.md",
        mime_type="text/markdown", size=1, sha256="a" * 64, object_key="k", node_id="n",
        contains_external_input=False, created_at=T0))
    await store.release_store.append_and_replace(ReleaseNode(
        release_id="rel_1", tenant_id=tenant, layer="artisan", target_name="doc", version="1.0.0",
        artifact_digest="sha256:" + "1" * 64, generation=1, state="active", actor=USER,
        created_at=T0))
    await store.plugin_collection_store.put_item(
        tenant_id=tenant, plugin_id="butler:topic-watch", user_id=USER, collection="watches",
        record_id="tw_1", data={"topic": "芯片"}, expected_version=None, now=1000.0)


async def _fill_everything(store: InMemoryControlPlane, identity: InMemoryIdentityStore,
                           tenant: str, key: str) -> None:
    """经公开接口写满控制面、21 个子存储与身份存储。"""
    await _populate_tenant(store, tenant, key)
    await _identity(identity, tenant)
    await _fill_agenda_and_connections(store, tenant)
    await _fill_memory_contexts(store, tenant)
    await _fill_butler(store, tenant)
    await _fill_records(store, tenant)


async def test_erase_tenant_memory_every_sub_store() -> None:
    """21 个子存储都有两个租户的数据；按顺序删掉一个，它一处不剩，另一个原样。"""
    store = InMemoryControlPlane()
    identity = InMemoryIdentityStore(store)
    store.coordination_store.bind_identity(identity)
    for tenant, key in (GONE, KEEP):
        await _fill_everything(store, identity, tenant, key)
    empty = [name for name in SUB_STORES if not _mentions(getattr(store, name), GONE[0], deep=False)]
    assert empty == [], f"这些子存储没写进数据：{empty}"
    unaware = [name for name in SUB_STORES if not getattr(store, name).holds_tenant(GONE[0])]
    assert unaware == [], f"这些子存储的 holds_tenant 没认出已有数据：{unaware}"
    keep_before = _shape(_mentions(store, KEEP[0]))

    gone_before = (_shape(_mentions(store, GONE[0])), _shape(_mentions(identity, GONE[0])))
    with pytest.raises(ConflictError):
        await store.erase_tenant(GONE[0])  # 顺序错 A：身份存储还有数据
    with pytest.raises(ConflictError):
        await identity.erase_tenant(GONE[0])  # 顺序错 B：控制面还引用着员工
    assert (_shape(_mentions(store, GONE[0])), _shape(_mentions(identity, GONE[0]))) \
        == gone_before, "顺序错时什么都不能删"
    await store.erase_tenant_data(GONE[0])
    assert await store.get_tenant(GONE[0]) is not None
    await identity.erase_tenant(GONE[0])
    await store.erase_tenant(GONE[0])

    assert _mentions(store, GONE[0]) == []
    assert [n for n in SUB_STORES if getattr(store, n).holds_tenant(GONE[0])] == []
    assert all(getattr(store, n).holds_tenant(KEEP[0]) for n in SUB_STORES)
    assert _mentions(identity, GONE[0]) == []
    assert _shape(_mentions(store, KEEP[0])) == keep_before
    assert await identity.get_user(KEEP[0], USER) is not None
    assert await identity.credentials.get_credential(KEEP[0], USER) is not None
    assert await store.get_tenant(GONE[0]) is None


async def test_identity_and_credential_erase(
        identity_stores: tuple[ControlPlaneStore, IdentityStore]) -> None:
    """身份与凭据：删一个租户的员工、凭据、设置链接，另一个租户原样（内存与 Postgres）。"""
    control, identity = identity_stores
    for tenant, key in (GONE, KEEP):
        await _populate_tenant(control, tenant, key)
        await _identity(identity, tenant)
    await identity.erase_tenant(GONE[0])
    assert await identity.get_user(GONE[0], USER) is None
    assert await identity.credentials.get_credential(GONE[0], USER) is None
    assert await identity.credentials.get_account_token(f"hash-{GONE[0]}", now=2.0) is None
    assert await identity.get_user(KEEP[0], USER) is not None
    assert await identity.credentials.get_credential(KEEP[0], USER) is not None
    assert await identity.credentials.get_account_token(f"hash-{KEEP[0]}", now=2.0) is not None
    await identity.erase_tenant(GONE[0])  # 可以重跑
    await control.erase_tenant(GONE[0])
    assert await control.get_tenant(GONE[0]) is None
    assert await control.get_tenant(KEEP[0]) is not None


def test_delete_order_children_first_and_cycle() -> None:
    """引用别人的表先删；自引用不算；不可延迟的外键成环报错。"""
    tables = {1: "xp_tenant", 2: "xp_user", 3: "xp_item", 4: "xp_unit"}
    edges = [(2, 1), (3, 2), (3, 1), (4, 4), (4, 1)]
    order = delete_order(tables, edges)
    assert order.index("xp_item") < order.index("xp_user") < order.index("xp_tenant")
    assert order.index("xp_unit") < order.index("xp_tenant")
    with pytest.raises(RuntimeError, match="成环"):
        delete_order({1: "a", 2: "b"}, [(1, 2), (2, 1)])


def test_identity_table_lists_agree() -> None:
    """身份表的删除顺序覆盖全部身份表；与凭据表不重叠。"""
    assert sorted(IDENTITY_ERASE_ORDER) == sorted(IDENTITY_TABLES)
    assert not set(IDENTITY_TABLES) & set(CREDENTIAL_TABLES)


async def _tenant_tables(conn: Any, namespace: SqlNamespace) -> list[str]:
    """本命名空间里带 tenant_id 的表。"""
    rows = await conn.fetch(
        "SELECT c.relname FROM pg_class c JOIN pg_namespace n ON n.oid = c.relnamespace "
        "JOIN pg_attribute a ON a.attrelid = c.oid AND a.attname = 'tenant_id' "
        "WHERE n.nspname = $1 AND c.relkind = 'r' ORDER BY 1", namespace.schema)
    return [row[0] for row in rows]


async def _counts(pool: asyncpg.Pool, namespace: SqlNamespace, tenant: str) -> dict[str, int]:
    """每张租户表里这个租户的行数（只列非零的）。"""
    counts: dict[str, int] = {}
    async with pool.acquire() as conn:
        for name in await _tenant_tables(conn, namespace):
            table = f'"{namespace.schema}"."{name}"'
            n = await conn.fetchval(f"SELECT count(*) FROM {table} WHERE tenant_id = $1",  # noqa: S608
                                    tenant)
            if n:
                counts[name] = n
    return counts


async def _insert_workspace_rows(pool: asyncpg.Pool, namespace: SqlNamespace, tenant: str) -> None:
    """直接写两行引用员工的控制面数据：工作台设置、工作台条目。"""
    async with pool.acquire() as conn:
        await conn.execute(
            f"INSERT INTO {namespace.table('workspace_settings')} (tenant_id, user_id, settings) "  # noqa: S608
            "VALUES ($1, $2, '{}'::jsonb)", tenant, USER)
        await conn.execute(
            f"INSERT INTO {namespace.table('workspace_item')} (tenant_id, user_id, item_id, kind, "  # noqa: S608
            "record) VALUES ($1, $2, 'i1', 'todo', '{}'::jsonb)", tenant, USER)


async def test_erase_tenant_postgres_order_and_every_table(postgres_dsn: str) -> None:
    """Postgres：顺序不对时抛 ``ConflictError`` 且什么都不删；按顺序删完每张表都没有这个租户。"""
    from server.kernel.owner.identity.postgres import PostgresIdentityStore

    async with _migrated_schema(postgres_dsn) as (pool, namespace):
        store = PostgresControlPlane(pool, namespace=namespace)
        identity = PostgresIdentityStore(pool, namespace=namespace)
        for tenant, key in (GONE, KEEP):
            await _populate_tenant(store, tenant, key)
            await _identity(identity, tenant)
            await _insert_workspace_rows(pool, namespace, tenant)
        before = await _counts(pool, namespace, GONE[0])
        assert {"xp_tenant", "xp_user", "xp_local_credential", "xp_workspace_item",
                "xp_session", "xp_audit"} <= set(before)
        keep = await _counts(pool, namespace, KEEP[0])

        with pytest.raises(ConflictError):
            await identity.erase_tenant(GONE[0])  # 顺序错 B：控制面还引用着员工
        assert await _counts(pool, namespace, GONE[0]) == before, "顺序错 B 时什么都不能删"
        with pytest.raises(ConflictError):
            await store.erase_tenant(GONE[0])  # 顺序错 A：身份表还引用着租户
        assert await _counts(pool, namespace, GONE[0]) == before, "顺序错 A 时什么都不能删"

        await store.erase_tenant_data(GONE[0])
        left = await _counts(pool, namespace, GONE[0])
        own = {namespace.prefix + t for t in (*IDENTITY_TABLES, *CREDENTIAL_TABLES)}
        assert set(left) - own == {"xp_tenant"}
        await identity.erase_tenant(GONE[0])
        await store.erase_tenant(GONE[0])
        assert await _counts(pool, namespace, GONE[0]) == {}
        assert await _counts(pool, namespace, KEEP[0]) == keep


async def test_erase_tenant_postgres_rejects_rls_tenant_table(postgres_dsn: str) -> None:
    """带 tenant_id 的表开了行级安全：报错，不悄悄跳过。"""
    async with _migrated_schema(postgres_dsn) as (pool, namespace):
        async with pool.acquire() as conn:
            await conn.execute(f"ALTER TABLE {namespace.table('secret')} ENABLE ROW LEVEL SECURITY")
        store = PostgresControlPlane(pool, namespace=namespace)
        with pytest.raises(RuntimeError, match="行级安全"):
            await store.erase_tenant_data("t-any")
