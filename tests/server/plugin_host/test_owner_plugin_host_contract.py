"""按主人插件宿主 ``OwnerPluginService`` 契约测试（内存、SQLite、Postgres）及自动回退/导出测试。"""

from __future__ import annotations

import asyncio
import io
import json
import sqlite3
import threading
import zipfile
from datetime import UTC, datetime
from typing import TYPE_CHECKING, Any

import asyncpg
import pytest

from server.contexts.vault.application.service import VaultService
from server.kernel.export import ExportSink
from server.kernel.plugins.host_v3.data_store import (
    DATA_COLLECTION,
    PluginDataExportable,
    ScopedPluginDataStore,
)
from server.kernel.plugins.host_v3.lifecycle import OwnerPluginService
from server.kernel.plugins.workers.test_runner import IsolatedPytestRunner
from server.kernel.storage.memory import MemoryStorage
from server.kernel.storage.objectstore import LocalObjectStore
from server.kernel.storage.postgres import PostgresStorage
from server.kernel.storage.sqlite import SqliteStorage
from tests.contracts.market_suite import OFFICIAL_PUBLIC, SEARCH_ID, plugin_archive, sign
from tests.contracts.plugin_host_suite import T0, A, B, OwnerPluginHostContract, PluginHostHarness
from tests.contracts.test_storage_postgres import close_env, open_env

if TYPE_CHECKING:
    from collections.abc import Callable, Iterable, Mapping, Sequence
    from pathlib import Path

    from server.kernel.scope import Label, OwnerId, Scope


def _step_coro(coro: Any) -> Any:
    """同步步进纯内存无阻塞协程（专供 ``MemoryStorage`` 在同步契约钩子中使用）。"""
    try:
        coro.send(None)
    except StopIteration as done:
        return done.value
    raise AssertionError("内存存储协程不应挂起等待 IO")


def _memory_data_hooks(
    store: ScopedPluginDataStore,
) -> tuple[Callable[[Scope, str, Mapping[str, Any]], None], Callable[[Scope, str], dict[str, Any]]]:
    """为内存存储构造同步读写 ``plugins.data`` 的测试钩子。"""

    def put_data(scope: Scope, plugin_id: str, items: Mapping[str, Any]) -> None:
        _step_coro(store.put_many(scope, plugin_id, items))

    def read_data(scope: Scope, plugin_id: str) -> dict[str, Any]:
        return dict(_step_coro(store.read_all(scope, plugin_id)))

    return put_data, read_data


def _sqlite_data_hooks(
    db_path: Path,
) -> tuple[Callable[[Scope, str, Mapping[str, Any]], None], Callable[[Scope, str], dict[str, Any]]]:
    """通过独立同步 ``sqlite3`` 连接读写同一 SQLite 库的 ``xp_documents``（``plugins.data``）。"""

    def put_data(scope: Scope, plugin_id: str, items: Mapping[str, Any]) -> None:
        now_iso = T0.isoformat()
        label_json = json.dumps({
            "compartment": {
                "kind": scope.compartment.kind,
                "realm_id": scope.compartment.realm_id,
            },
            "trust": "owner",
            "sensitivity": "normal",
        })
        with sqlite3.connect(db_path) as conn:
            for key, value in items.items():
                doc_id = f"{plugin_id}:{key}"
                body = json.dumps({"plugin_id": plugin_id, "key": key, "value": value}, ensure_ascii=False)
                row = conn.execute(
                    "SELECT version FROM xp_documents WHERE owner_id = ? AND collection = ? AND id = ?",
                    (str(scope.owner_id), DATA_COLLECTION, doc_id),
                ).fetchone()
                if row is None:
                    conn.execute(
                        "INSERT INTO xp_documents "
                        "(owner_id, collection, id, version, body, label, updated_at) "
                        "VALUES (?, ?, ?, 1, ?, ?, ?)",
                        (str(scope.owner_id), DATA_COLLECTION, doc_id, body, label_json, now_iso),
                    )
                else:
                    conn.execute(
                        "UPDATE xp_documents SET version = ?, body = ?, updated_at = ? "
                        "WHERE owner_id = ? AND collection = ? AND id = ?",
                        (int(row[0]) + 1, body, now_iso, str(scope.owner_id), DATA_COLLECTION, doc_id),
                    )
            conn.commit()

    def read_data(scope: Scope, plugin_id: str) -> dict[str, Any]:
        with sqlite3.connect(db_path) as conn:
            rows = conn.execute(
                "SELECT body FROM xp_documents WHERE owner_id = ? AND collection = ?",
                (str(scope.owner_id), DATA_COLLECTION),
            ).fetchall()
        result: dict[str, Any] = {}
        for (raw_body,) in rows:
            parsed = json.loads(raw_body)
            if parsed.get("plugin_id") == plugin_id:
                result[str(parsed["key"])] = parsed["value"]
        return result

    return put_data, read_data


class TestMemoryOwnerPluginHost(OwnerPluginHostContract):
    """真实现 ``OwnerPluginService`` + ``IsolatedPytestRunner`` 在内存存储上过全套契约。"""

    def make_host(
        self, clock: Callable[[], datetime], *, official_keys: Sequence[str]
    ) -> PluginHostHarness:
        storage = MemoryStorage()
        service = OwnerPluginService(storage, clock=clock, official_keys=official_keys)
        put_data, read_data = _memory_data_hooks(service.data_store)
        return PluginHostHarness(
            host=service,
            sandbox=IsolatedPytestRunner(),
            put_data=put_data,
            read_data=read_data,
        )


class TestSqliteOwnerPluginHost(OwnerPluginHostContract):
    """真实现 ``OwnerPluginService`` + ``IsolatedPytestRunner`` 在 SQLite 存储上过全套契约。"""

    @pytest.fixture(autouse=True)
    async def _sqlite_storage(self, tmp_path: Path) -> Any:
        self._db_path = tmp_path / "plugins.db"
        self._storage = await SqliteStorage.open(self._db_path, blob_dir=tmp_path / "blobs")
        try:
            yield
        finally:
            await self._storage.close()

    def make_host(
        self, clock: Callable[[], datetime], *, official_keys: Sequence[str]
    ) -> PluginHostHarness:
        service = OwnerPluginService(self._storage, clock=clock, official_keys=official_keys)
        put_data, read_data = _sqlite_data_hooks(self._db_path)
        return PluginHostHarness(
            host=service,
            sandbox=IsolatedPytestRunner(),
            put_data=put_data,
            read_data=read_data,
        )


@pytest.mark.postgres
class TestPostgresOwnerPluginHost(OwnerPluginHostContract):
    """真实现 ``OwnerPluginService`` + ``IsolatedPytestRunner`` 在 Postgres 存储上过全套契约。"""

    @pytest.fixture(autouse=True)
    async def _pg_storage(self, postgres_dsn: str, tmp_path: Path) -> Any:
        self._dsn = postgres_dsn
        self._env = await open_env(postgres_dsn)
        self._pool = await asyncpg.create_pool(
            postgres_dsn, user=self._env.role, password=self._env.password, min_size=1, max_size=4
        )
        self._storage = await PostgresStorage.open(
            self._pool, self._env.namespace, blobs=LocalObjectStore(tmp_path / "pg_blobs")
        )
        try:
            yield
        finally:
            await self._pool.close()
            await close_env(self._env)

    def _run_pg_sync(self, coro_factory: Callable[[], Any]) -> Any:
        """在独立后台线程事件循环中同步执行一次 Postgres 读写，避免阻塞主测试循环。"""
        out: list[Any] = []
        err: list[BaseException] = []

        def _worker() -> None:
            loop = asyncio.new_event_loop()
            try:
                out.append(loop.run_until_complete(coro_factory()))
            except BaseException as exc:
                err.append(exc)
            finally:
                loop.close()

        thread = threading.Thread(target=_worker, daemon=True)
        thread.start()
        thread.join(timeout=15.0)
        if err:
            raise err[0]
        return out[0] if out else None

    def make_host(
        self, clock: Callable[[], datetime], *, official_keys: Sequence[str]
    ) -> PluginHostHarness:
        service = OwnerPluginService(self._storage, clock=clock, official_keys=official_keys)
        schema = self._env.namespace.schema

        def put_data(scope: Scope, plugin_id: str, items: Mapping[str, Any]) -> None:
            label_json = json.dumps({
                "compartment": {
                    "kind": scope.compartment.kind,
                    "realm_id": scope.compartment.realm_id,
                },
                "trust": "owner",
                "sensitivity": "normal",
            })

            async def _write() -> None:
                conn = await asyncpg.connect(self._dsn)
                try:
                    for key, value in items.items():
                        doc_id = f"{plugin_id}:{key}"
                        body = json.dumps({"plugin_id": plugin_id, "key": key, "value": value})
                        await conn.execute(
                            f'INSERT INTO "{schema}".xp_documents '
                            "(owner_id, collection, id, version, body, label, updated_at) "
                            "VALUES ($1, $2, $3, 1, $4::jsonb, $5::jsonb, $6) "
                            "ON CONFLICT (owner_id, collection, id) DO UPDATE SET "
                            "version = xp_documents.version + 1, body = EXCLUDED.body, updated_at = EXCLUDED.updated_at",
                            str(scope.owner_id),
                            DATA_COLLECTION,
                            doc_id,
                            body,
                            label_json,
                            T0,
                        )
                finally:
                    await conn.close()

            self._run_pg_sync(_write)

        def read_data(scope: Scope, plugin_id: str) -> dict[str, Any]:
            async def _read() -> dict[str, Any]:
                conn = await asyncpg.connect(self._dsn)
                try:
                    rows = await conn.fetch(
                        f'SELECT body::text FROM "{schema}".xp_documents WHERE owner_id = $1 AND collection = $2',
                        str(scope.owner_id),
                        DATA_COLLECTION,
                    )
                    res: dict[str, Any] = {}
                    for row in rows:
                        parsed = json.loads(row["body"])
                        if parsed.get("plugin_id") == plugin_id:
                            res[str(parsed["key"])] = parsed["value"]
                    return res
                finally:
                    await conn.close()

            return dict(self._run_pg_sync(_read))

        return PluginHostHarness(
            host=service,
            sandbox=IsolatedPytestRunner(),
            put_data=put_data,
            read_data=read_data,
        )


class _CrashingVersionProbe:
    """模拟升级到 ``1.1.0`` 后启动即崩溃、``1.0.0`` 正常的探活器。"""

    async def probe(self, scope: Scope, record: Any, archive: bytes) -> bool:
        del scope, archive
        if record.plugin.version == "1.1.0":
            raise RuntimeError("new version crashed on boot")
        return True


async def test_upgrade_crash_auto_rolls_back_to_previous_version() -> None:
    """插件从 1.0.0 升级到启动即崩溃的 1.1.0，首次探活失败自动回退到 1.0.0 并留事件。"""
    storage = MemoryStorage()
    service = OwnerPluginService(
        storage,
        clock=lambda: T0,
        official_keys=[OFFICIAL_PUBLIC],
        probe=_CrashingVersionProbe(),
    )
    v1_zip, v1_raw = plugin_archive(version="1.0.0")
    v2_zip, v2_raw = plugin_archive(version="1.1.0", body="raise SystemExit(1)\n")
    await service.install(A, v1_zip, signature=sign(v1_zip, v1_raw))
    upgraded = await service.install(A, v2_zip, signature=sign(v2_zip, v2_raw))
    assert (upgraded.version, upgraded.previous_version) == ("1.1.0", "1.0.0")

    active, rolled_back = await service.probe_or_auto_rollback(A, SEARCH_ID)
    assert rolled_back is True
    assert (active.version, active.previous_version) == ("1.0.0", None)
    # 回退到 1.0.0 后再次探活正常
    active_again, rolled_again = await service.probe_or_auto_rollback(A, SEARCH_ID)
    assert rolled_again is False
    assert active_again.version == "1.0.0"

    events = await storage.read(A, types={"plugins.PluginRolledBack"})
    assert len(events) == 1
    assert events[0].payload["version"] == "1.0.0"
    assert events[0].payload["from_version"] == "1.1.0"


async def test_uninstall_export_writes_zip_to_vault_and_cleans_data() -> None:
    """卸载选 ``export`` 时在主人资料库生成可解压的数据导出 zip，并清空插件命名空间数据。"""
    storage = MemoryStorage()
    vault = VaultService(storage, clock=lambda: T0)

    class _VaultArchiver:
        async def store_export(
            self, scope: Scope, name: str, data: bytes, content_type: str, *, label: Label
        ) -> str:
            ref = await vault.store(scope, name, data, content_type, label=label)
            return ref.id

    service = OwnerPluginService(
        storage,
        clock=lambda: T0,
        official_keys=[OFFICIAL_PUBLIC],
        archiver=_VaultArchiver(),
    )
    archive, raw = plugin_archive(version="1.0.0")
    await service.install(A, archive, signature=sign(archive, raw))
    await service.data_store.put_many(A, SEARCH_ID, {"query_count": 42, "region": "cn"})

    res = await service.uninstall(A, SEARCH_ID, data_action="export")
    assert res["data_items"] == 2
    assert isinstance(res["export_ref"], str) and res["export_ref"]
    assert await service.data_store.read_all(A, SEARCH_ID) == {}

    content = await vault.get(A, res["export_ref"])
    with zipfile.ZipFile(io.BytesIO(content.data)) as zf:
        manifest = json.loads(zf.read("manifest.json").decode("utf-8"))
        lines = [json.loads(line) for line in zf.read("data.jsonl").decode("utf-8").splitlines() if line]
    assert manifest["plugin_id"] == SEARCH_ID
    assert manifest["items"] == 2
    assert {row["key"]: row["value"] for row in lines} == {"query_count": 42, "region": "cn"}


class _RecordingSink(ExportSink):
    """收集导出包 JSONL 与文件的内存写入端。"""

    def __init__(self) -> None:
        self.jsonl: dict[str, list[dict[str, Any]]] = {}
        self.files: dict[str, bytes] = {}

    def write_jsonl(self, name: str, rows: Iterable[dict[str, Any]]) -> None:
        self.jsonl[name] = list(rows)

    def write_file(self, path: str, data: bytes) -> None:
        self.files[path] = data


class _RecordingStopper:
    """记录被停掉的 worker。"""

    def __init__(self) -> None:
        self.stopped_owners: list[str] = []
        self.stopped_plugins: list[tuple[str, str]] = []

    async def stop_plugin(self, owner_id: OwnerId, plugin_id: str) -> None:
        self.stopped_plugins.append((str(owner_id), plugin_id))

    async def stop_owner(self, owner_id: OwnerId) -> None:
        self.stopped_owners.append(str(owner_id))


async def test_exportable_stops_workers_and_erases_only_target_owner() -> None:
    """``PluginDataExportable`` 导出与注销：先停本主人 worker 再删净数据，主人 B 零影响。"""
    storage = MemoryStorage()
    stopper = _RecordingStopper()
    service = OwnerPluginService(
        storage, clock=lambda: datetime(2026, 12, 7, 10, tzinfo=UTC),
        official_keys=[OFFICIAL_PUBLIC], stopper=stopper,
    )
    archive, raw = plugin_archive(version="1.0.0")
    await service.install(A, archive, signature=sign(archive, raw))
    await service.install(B, archive, signature=sign(archive, raw))
    await service.data_store.put_many(A, SEARCH_ID, {"a": 1})
    await service.data_store.put_many(B, SEARCH_ID, {"b": 2})

    exportable = PluginDataExportable(storage, stopper=stopper)
    sink = _RecordingSink()
    await exportable.export(A, sink)
    assert len(sink.jsonl["plugins/installed"]) == 1
    assert len(sink.jsonl["plugins/data"]) == 1

    await exportable.erase(A)
    assert stopper.stopped_owners == [str(A.owner_id)]
    assert await service.list_installed(A) == []
    assert await service.data_store.read_all(A, SEARCH_ID) == {}
    # 主人 B 毫发无损
    assert len(await service.list_installed(B)) == 1
    assert await service.data_store.read_all(B, SEARCH_ID) == {"b": 2}
