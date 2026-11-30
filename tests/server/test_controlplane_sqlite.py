"""SQLite 控制面（单人自托管）：A 层落库与重开、并发、与核心存储共用库文件、B 层计数与警告、
旧功能拒绝、后端登记、注销顺序。

契约用例（``test_controlplane_contract.py``）经 ``tests/support/store_backends/sqlite.py`` 的夹具自动
多跑一遍 ``sqlite`` 参数；这里只放 SQLite 特有的用例。
"""

from __future__ import annotations

import asyncio
import base64
import inspect
import logging
import sqlite3
from datetime import UTC, datetime, timedelta, timezone
from typing import TYPE_CHECKING, Any

import pytest

from server.contexts.steward.butler.task_board import MemoryTaskBoardStore
from server.kernel.config import ServerConfig
from server.kernel.errors import ConfigError, ConflictError, SessionBusyError
from server.kernel.owner.identity import InMemoryIdentityStore
from server.kernel.owner.identity.models import UserRecord
from server.kernel.owner.tenancy import ApiKeyRecord, QuotaLimits, Tenant
from server.kernel.storage.controlplane import (
    AuditQuery,
    AuditRecord,
    ControlPlaneStore,
    PackageVersionRecord,
    SecretRecord,
    SessionRecord,
)
from server.kernel.storage.controlplane.backends import opener_for, registered_backends
from server.kernel.storage.controlplane.backends.sqlite import (
    LEGACY_FEATURES,
    open_sqlite_control_plane,
)
from server.kernel.storage.controlplane.memory import SUB_STORES, InMemoryControlPlane
from server.kernel.storage.controlplane.sqlite import (
    KERNEL_SUB_STORES,
    LEGACY_SUB_STORES,
    SqliteControlPlane,
)
from server.kernel.storage.controlplane.sqlite_plugin_collections import (
    SqlitePluginCollectionBackend,
)
from server.kernel.storage.controlplane.sqlite_receipts import SqliteReceiptStore
from server.kernel.storage.controlplane.sqlite_spans import SqliteSpanStore
from server.kernel.storage.controlplane.sqlite_transcripts import SqliteTranscriptIndexStore
from server.kernel.storage.sqlite import SqliteStorage
from server.kernel.telemetry.tracing.models import SpanFact, TraceOwner
from server.kernel.telemetry.transcripts.models import TranscriptIndexRecord
from tests.contracts.storage_suite import A, put

if TYPE_CHECKING:
    from collections.abc import AsyncIterator
    from pathlib import Path

KEY = base64.b64encode(b"k" * 32).decode()


def _config(tmp_path: Path, **sections: Any) -> ServerConfig:
    """一份 ``control_plane.backend=sqlite`` 的合法配置；``sections`` 覆盖顶层分段。"""
    data: dict[str, Any] = {
        "data_dir": str(tmp_path / "data"),
        "root_key_hash": "a" * 64,
        "master_keys": {"k1": KEY},
        "primary_master_key": "k1",
        "models": {
            "base_url": "http://gateway:4000/v1",
            "api_key": "sk",
            "tiers": {"fast": {"model": "s"}, "balanced": {"model": "m"},
                      "deep": {"model": "l"}},
        },
        "control_plane": {"backend": "sqlite"},
    }
    data.update(sections)
    return ServerConfig.model_validate(data)


@pytest.fixture
async def control(tmp_path: Path) -> AsyncIterator[SqliteControlPlane]:
    """临时目录里的一个 SQLite 控制面。"""
    opened = await SqliteControlPlane.open(tmp_path / "xuanpu.db")
    try:
        yield opened
    finally:
        await opened.close()


def _session(tenant: str, session_id: str, **kwargs: Any) -> SessionRecord:
    """构造会话记录。"""
    return SessionRecord(session_id=session_id, tenant_id=tenant, package="support",
                         version="1.0.0", entry="triage", created_at=1.0, updated_at=1.0,
                         created_by="key:abc", **kwargs)


def _package(tenant: str, version: str) -> PackageVersionRecord:
    """构造业务包版本记录。"""
    return PackageVersionRecord(tenant_id=tenant, name="support", version=version,
                                digest="sha256:" + "0" * 64, manifest_yaml="a: 1\n",
                                location="x.zip", published_at=1.0, published_by="key:a")


async def _populate(store: SqliteControlPlane, tenant: str, key_id: str) -> None:
    """给一个租户写满 A 层各类数据。"""
    await store.create_tenant(Tenant(
        tenant_id=tenant, name=tenant.upper(), created_at=1.5,
        quota=QuotaLimits(max_active_sessions=3, max_daily_tokens=10**12, max_concurrent_turns=2)))
    await store.create_api_key(ApiKeyRecord(key_id, tenant, "ci", "tenant_admin", "h", 1.0,
                                            can_act_as_user=True))
    await store.add_package_version(_package(tenant, "1.0.0"))
    await store.set_active_version(tenant, "support", "1.0.0", at=2.0)
    await store.put_secret(SecretRecord(tenant, "api-key", bytes(range(256)), 1.0, "key:a"))
    await store.create_session(_session(tenant, "s1", user_id="usr_a", work_task_id="wt1",
                                        contains_external_input=True,
                                        metadata={"客户": "C-42"}))
    await store.acquire_lease(tenant, "s1", owner="w1", now=10.0, ttl_seconds=30)
    await store.add_usage(tenant, "2026-12-01", input_tokens=1, output_tokens=2,
                          total_tokens=3, turns=1)
    await store.append_audit([
        AuditRecord(tenant_id=tenant, source="engine", kind="k", at=1.0, actor="engine",
                    session_id="s1", stream="st", seq=0, data={"submission_id": "x", "n": 1},
                    user_id="usr_a"),
        AuditRecord(tenant_id=tenant, source="control", kind="c", at=2.0, actor="key:a"),
    ])


async def _view(store: SqliteControlPlane, tenant: str, key_id: str) -> list[object]:
    """读回一个租户的 A 层数据。"""
    return [
        await store.get_tenant(tenant), await store.get_api_key(key_id),
        await store.list_api_keys(tenant), await store.list_package_versions(tenant),
        await store.get_active_version(tenant, "support"), await store.get_secret(tenant, "api-key"),
        await store.list_secret_names(tenant), await store.get_session(tenant, "s1"),
        await store.list_sessions(tenant),
        await store.scan_user_sessions(tenant, "usr_a"),
        await store.count_active_sessions(tenant),
        await store.list_usage(tenant, since="2026-01-01", until="2026-12-31"),
        await store.query_audit(tenant, AuditQuery()),
    ]


def test_every_protocol_method_is_sqlite_backed() -> None:
    """协议的每个方法都在 ``SqliteControlPlane`` 自己身上定义；子存储分层与 21 个一一对应。"""
    methods = [name for name, value in vars(ControlPlaneStore).items()
               if not name.startswith("_") and inspect.isfunction(value)]
    assert len(methods) == 32  # 设计稿写的 30 不含后加的 erase_tenant_data 与 erase_tenant
    assert [name for name in methods if name not in SqliteControlPlane.__dict__] == []
    assert len(LEGACY_SUB_STORES) == 17
    assert len(KERNEL_SUB_STORES) == 4
    assert sorted((*LEGACY_SUB_STORES, *KERNEL_SUB_STORES)) == sorted(SUB_STORES)


async def test_implements_protocol(control: SqliteControlPlane) -> None:
    """满足 ``ControlPlaneStore`` 协议。"""
    assert isinstance(control, ControlPlaneStore)


async def test_reopen_keeps_a_layer(tmp_path: Path) -> None:
    """关库重开：A 层逐项读回相等；租户也镜像回了 ``legacy``。"""
    path = tmp_path / "xuanpu.db"
    first = await SqliteControlPlane.open(path)
    try:
        await _populate(first, "acme", "aaaaaaaaaaaa")
        before = await _view(first, "acme", "aaaaaaaaaaaa")
    finally:
        await first.close()
    session = before[7]
    assert isinstance(session, SessionRecord)
    assert (session.owner, session.lease_expires_at, session.metadata) == ("w1", 40.0,
                                                                           {"客户": "C-42"})
    second = await SqliteControlPlane.open(path)
    try:
        assert await _view(second, "acme", "aaaaaaaaaaaa") == before
        assert await second.legacy.get_tenant("acme") == before[0]
    finally:
        await second.close()


async def test_lease_race_50_one_winner(control: SqliteControlPlane) -> None:
    """50 个并发抢同一会话：恰好一个成功。"""
    await control.create_tenant(Tenant(tenant_id="acme", name="A"))
    await control.create_session(_session("acme", "s1"))

    async def attempt(owner: str) -> str | None:
        try:
            await control.acquire_lease("acme", "s1", owner=owner, now=100.0, ttl_seconds=30)
        except SessionBusyError:
            return None
        return owner

    winners = [w for w in await asyncio.gather(*(attempt(f"w{i}") for i in range(50))) if w]
    assert len(winners) == 1
    final = await control.get_session("acme", "s1")
    assert final is not None
    assert final.owner == winners[0]


async def test_usage_race_100_not_lost(control: SqliteControlPlane) -> None:
    """100 个并发累加不丢数。"""
    await control.create_tenant(Tenant(tenant_id="acme", name="A"))
    await asyncio.gather(*(
        control.add_usage("acme", "2026-12-01", input_tokens=3, output_tokens=2,
                          total_tokens=5, turns=1)
        for _ in range(100)))
    total = await control.get_usage("acme", "2026-12-01")
    assert (total.total_tokens, total.turns, total.input_tokens) == (500, 100, 300)


async def test_shares_file_with_core_storage(tmp_path: Path) -> None:
    """同一个 ``xuanpu.db`` 上核心存储与控制面并发各写 50 次，全部成功。"""
    path = tmp_path / "xuanpu.db"
    storage = await SqliteStorage.open(path, blob_dir=tmp_path / "blobs", migration_sets=("core",))
    control = await SqliteControlPlane.open(path)
    try:
        await control.create_tenant(Tenant(tenant_id="acme", name="A"))
        docs = [put(storage, A, "notes", f"n{i}", {"i": i}) for i in range(50)]
        usage = [control.add_usage("acme", "2026-12-01", input_tokens=1, output_tokens=1,
                                   total_tokens=2, turns=1) for _ in range(50)]
        results = await asyncio.gather(*docs, *usage)
        assert len(results) == 100
        assert len((await storage.documents.query(A, "notes", limit=100)).items) == 50
        assert (await control.get_usage("acme", "2026-12-01")).turns == 50
    finally:
        await control.close()
        await storage.close()


async def test_legacy_calls_counted_and_warned(tmp_path: Path,
                                               caplog: pytest.LogCaptureFixture) -> None:
    """开库时警告列出 B 层子存储「不跨重启」；B 层异步方法每调一次计一次，类型不变。"""
    with caplog.at_level(logging.WARNING):
        control = await SqliteControlPlane.open(tmp_path / "xuanpu.db")
    try:
        assert "reminder_store" in caplog.text
        assert "不跨重启" in caplog.text
        assert sum(control.legacy_calls.values()) == 0
        board = control.task_board_store
        assert isinstance(board, MemoryTaskBoardStore)
        assert board is control.legacy.task_board_store
        owner = TraceOwner(tenant_id="acme", user_id="usr_a")
        assert await board.find_by_trace(owner, "tr1") is None
        assert control.legacy_calls["task_board_store.find_by_trace"] == 1
        assert board.holds_tenant("acme") is False  # 探查不计
        assert sum(control.legacy_calls.values()) == 1
        # 同步的数据方法也计；装配方法（bind_*）不计
        assert control.coordination_store.profile_source("acme") is None
        assert control.legacy_calls["coordination_store.profile_source"] == 1
        control.reminder_store.bind_identity(lambda tenant, user: True)
        assert "reminder_store.bind_identity" not in control.legacy_calls
        assert sum(control.legacy_calls.values()) == 2
    finally:
        await control.close()


async def test_legacy_cannot_be_shared(tmp_path: Path) -> None:
    """同一个 ``legacy`` 给第二个 SQLite 控制面用：抛 ``ValueError``（否则会重复计数）。"""
    legacy = InMemoryControlPlane()
    first = await SqliteControlPlane.open(tmp_path / "a.db", legacy=legacy)
    try:
        assert first.legacy is legacy
        with pytest.raises(ValueError, match="legacy 不能共用"):
            await SqliteControlPlane.open(tmp_path / "b.db", legacy=legacy)
    finally:
        await first.close()


def _enabled(name: str) -> dict[str, Any]:
    """把某项旧功能打开的配置分段（有租户名单的给一个租户）。"""
    section = ServerConfig.model_fields[name].annotation
    assert section is not None
    fields: dict[str, Any] = {"enabled": True}
    for list_field in ("tenants", "tenant_ids"):
        if list_field in section.model_fields:  # type: ignore[union-attr]
            fields[list_field] = ["acme"]
    extra: dict[str, Any] = {name: fields}
    if name == "butler":  # 管家要求名单内租户同时开执行追踪
        extra["execution_trace"] = {"enabled": True, "tenants": ["acme"]}
    return extra


@pytest.mark.parametrize("name", LEGACY_FEATURES)
async def test_legacy_features_rejected(tmp_path: Path, name: str) -> None:
    """SQLite 模式下打开任何一项旧功能：打开即失败，错误里有它的名字。"""
    config = _config(tmp_path, **_enabled(name))
    with pytest.raises(ConfigError, match=f"SQLite 自托管不支持旧功能.*{name}"):
        await open_sqlite_control_plane(config)
    assert not (tmp_path / "data" / "xuanpu.db").exists()


async def test_backend_registered(tmp_path: Path) -> None:
    """后端已登记；默认库文件是 ``<data_dir>/xuanpu.db``，给了 ``sqlite.path`` 就用它。"""
    assert "sqlite" in registered_backends()
    stores = await opener_for("sqlite")(_config(tmp_path))
    try:
        assert isinstance(stores.control, SqliteControlPlane)
        assert isinstance(stores.identity, InMemoryIdentityStore)
        assert (tmp_path / "data" / "xuanpu.db").exists()
    finally:
        await stores.close()
    custom = tmp_path / "elsewhere" / "plane.db"
    stores = await opener_for("sqlite")(_config(
        tmp_path, control_plane={"backend": "sqlite", "sqlite": {"path": str(custom)}}))
    try:
        assert custom.exists()
    finally:
        await stores.close()


def _rows_of(path: Path, tenant: str) -> dict[str, int]:
    """库里每张带 ``tenant_id`` 的表里这个租户的行数。"""
    conn = sqlite3.connect(path)
    try:
        tables = [row[0] for row in conn.execute(
            "SELECT name FROM sqlite_master WHERE type = 'table' ORDER BY name")]
        counts: dict[str, int] = {}
        for table in tables:
            columns = {row[1] for row in conn.execute(f'PRAGMA table_info("{table}")')}
            if "tenant_id" in columns:
                counts[table] = conn.execute(
                    f'SELECT count(*) FROM "{table}" WHERE tenant_id = ?',  # noqa: S608
                    (tenant,)).fetchone()[0]
        return counts
    finally:
        conn.close()


async def test_erase_order_with_identity(tmp_path: Path) -> None:
    """身份存储还有员工时删租户行被拒、什么都不删；按三步顺序删完，另一个租户原样。"""
    path = tmp_path / "xuanpu.db"
    control = await SqliteControlPlane.open(path)
    identity = InMemoryIdentityStore(control.legacy)
    try:
        await _populate(control, "gone", "aaaaaaaaaaaa")
        await _populate(control, "keep", "bbbbbbbbbbbb")
        for tenant in ("gone", "keep"):
            await _kernel_sub_rows(control, tenant)
        keep_subs = _rows_of(path, "keep")
        await identity.create_user(UserRecord(tenant_id="gone", user_id="usr_a",
                                              display_name="甲", created_at=1.0))
        keep_before = await _view(control, "keep", "bbbbbbbbbbbb")
        gone_rows = _rows_of(path, "gone")
        assert len(gone_rows) == 13  # A 层 8 张 + 内核子存储 5 张
        assert all(count > 0 for count in gone_rows.values())

        with pytest.raises(ConflictError):
            await control.erase_tenant("gone")
        assert _rows_of(path, "gone") == gone_rows
        assert await control.legacy.get_tenant("gone") is not None

        await control.erase_tenant_data("gone")
        assert set(_rows_of(path, "gone").items()) == {
            (table, 1 if table == "xp_tenant" else 0) for table in gone_rows}
        await identity.erase_tenant("gone")
        await control.erase_tenant("gone")
        assert set(_rows_of(path, "gone").values()) == {0}
        assert await control.get_tenant("gone") is None
        assert await control.legacy.get_tenant("gone") is None
        assert await _view(control, "keep", "bbbbbbbbbbbb") == keep_before
        assert _rows_of(path, "keep") == keep_subs
        assert sum(control.legacy_calls.values()) == 0  # 注销清理 B 层不算使用
    finally:
        await control.close()


async def _kernel_sub_rows(store: SqliteControlPlane, tenant: str) -> dict[str, object]:
    """给一个租户的四个内核子存储各写一批数据（会话 ``s1`` 须已存在），返回读回值。"""
    # 回执：认领 -> 绑定提交 -> 结算（带审计）
    receipt = await store.operation_receipts.claim(tenant, "s1", {"req_1": {"ok": True}}, at=5.0)
    await store.operation_receipts.submitted(tenant, receipt.operation_id, "sub_1", at=6.0)
    await store.operation_receipts.settle(
        tenant, receipt.operation_id, "applied",
        AuditRecord(tenant_id=tenant, source="control", kind="approval.applied", at=7.0,
                    actor="key:a", session_id="s1", data={"operation_id": receipt.operation_id}),
        at=7.0)
    # 追踪：一条 trace、两条事实；起止时间带非 UTC 时区，读回要与写入完全相等
    zone = timezone(timedelta(hours=8))
    owner = TraceOwner(tenant_id=tenant, user_id="usr_a")
    start = datetime(2026, 11, 30, 9, 0, 0, 123456, tzinfo=zone)
    await store.trace_store.open_trace(owner, trace_id=f"trc_{tenant}", origin="user",
                                       title="查工单", at=start)
    await store.trace_store.apply(owner, f"trc_{tenant}", [
        SpanFact(seq=1, span_id="sp_1", at=start, kind="butler", name="管家", state="running"),
        SpanFact(seq=2, span_id="sp_1", at=start + timedelta(seconds=2), state="completed"),
    ])
    # 转写索引与插件集合
    index = TranscriptIndexRecord(
        tenant_id=tenant, span_id="sp_1", trace_id=f"trc_{tenant}", user_id="usr_a", kind="butler",
        node_id="n1", local_relpath="a/b.jsonl", status="failed",
        created_at=datetime(2026, 11, 30, 9, 0, 0, 654321, tzinfo=zone))
    await store.transcript_store.upsert(index)
    await store.plugin_collection_store.put_item(
        tenant_id=tenant, plugin_id="notes", user_id="usr_a", collection="c", record_id="r1",
        data={"标题": "甲"}, expected_version=None, now=9.0)
    return {
        "receipt": receipt, "trace": await store.trace_store.get(owner, f"trc_{tenant}"),
        "index": await store.transcript_store.get(tenant, "sp_1"),
        "item": await store.plugin_collection_store.get_item(tenant, "notes", "usr_a", "c", "r1"),
        "replay": await store.operation_receipts.claim(tenant, "s1", {"req_1": {"ok": True}},
                                                       at=8.0),
    }


async def test_kernel_substores_are_sqlite_and_survive_reopen(tmp_path: Path) -> None:
    """四个内核子存储是 SQLite 实现，关库重开后数据原样读回；结算的审计同事务落库。"""
    path = tmp_path / "xuanpu.db"
    first = await SqliteControlPlane.open(path)
    try:
        assert isinstance(first.operation_receipts, SqliteReceiptStore)
        assert isinstance(first.trace_store, SqliteSpanStore)
        assert isinstance(first.transcript_store, SqliteTranscriptIndexStore)
        assert isinstance(first.plugin_collection_store, SqlitePluginCollectionBackend)
        assert first.plugin_collection_store.is_shared is True
        await _populate(first, "acme", "aaaaaaaaaaaa")
        before = await _kernel_sub_rows(first, "acme")
        assert before["replay"].replay is True  # type: ignore[attr-defined]
        assert before["trace"].spans[0].state == "completed"  # type: ignore[attr-defined]
        audits = await first.query_audit("acme", AuditQuery(kind="approval.applied"))
        assert [a.data["operation_id"] for a in audits] == [
            before["receipt"].operation_id]  # type: ignore[attr-defined]
    finally:
        await first.close()
    second = await SqliteControlPlane.open(path)
    try:
        owner = TraceOwner(tenant_id="acme", user_id="usr_a")
        view = await second.trace_store.get(owner, "trc_acme")
        assert view == before["trace"]
        # 偏移与微秒都要原样往返：只比较相等会放过「换算成 UTC 后仍相等」的情况
        assert view.trace.created_at.isoformat() == "2026-11-30T09:00:00.123456+08:00"
        assert view.spans[0].started_at.isoformat() == "2026-11-30T09:00:00.123456+08:00"
        reread = await second.transcript_store.get("acme", "sp_1")
        assert reread.created_at.isoformat() == "2026-11-30T09:00:00.654321+08:00"
        assert await second.transcript_store.get("acme", "sp_1") == before["index"]
        assert await second.plugin_collection_store.get_item(
            "acme", "notes", "usr_a", "c", "r1") == before["item"]
        again = await second.operation_receipts.claim("acme", "s1", {"req_1": {"ok": True}},
                                                      at=9.0)
        assert (again.operation_id, again.state, again.replay) == (
            before["receipt"].operation_id, "applied", True)  # type: ignore[attr-defined]
        assert len(await second.query_audit("acme", AuditQuery(kind="approval.applied"))) == 1
    finally:
        await second.close()


async def test_trace_list_pages_with_consistent_total(control: SqliteControlPlane) -> None:
    """分页列表：总数在过滤后、分页前；游标翻页不重不漏；空页也带着总数。"""
    await control.create_tenant(Tenant(tenant_id="acme", name="A", created_at=1.0))
    owner = TraceOwner(tenant_id="acme", user_id="usr_a")
    base = datetime(2026, 11, 30, 9, 0, tzinfo=UTC)
    for n in range(5):
        await control.trace_store.open_trace(owner, trace_id=f"trc_{n}", origin="user",
                                             title="t", at=base + timedelta(seconds=n))
    first = await control.trace_store.list(owner, limit=2)
    second = await control.trace_store.list(owner, limit=2, cursor=first.next_cursor)
    last = await control.trace_store.list(owner, limit=2, cursor=second.next_cursor)
    ids = [t.trace_id for page in (first, second, last) for t in page.items]
    assert ids == ["trc_4", "trc_3", "trc_2", "trc_1", "trc_0"]
    assert (first.total, second.total, last.total, last.next_cursor) == (5, 5, 5, None)
    empty = await control.trace_store.list(owner, active=True)
    assert (empty.items, empty.total) == ((), 0)
