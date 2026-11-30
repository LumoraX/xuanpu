"""``erase_tenant`` 的实现细节用例：内存版删后整张对象图里找不到这个租户；Postgres 版每张带
``tenant_id`` 的表都删干净、外键顺序对。通用的契约用例在 ``test_controlplane_contract.py``。
"""

from __future__ import annotations

import dataclasses
from typing import TYPE_CHECKING, Any

import pytest

from server.contexts.workshop.capabilities.bindings import InvocationBinding
from server.kernel.storage.controlplane import InMemoryControlPlane
from server.kernel.storage.controlplane.memory_erase import scrub_tenant
from server.kernel.storage.controlplane.postgres import PostgresControlPlane
from server.kernel.storage.controlplane.postgres_erase import delete_order
from tests.server.conftest import _migrated_schema
from tests.server.test_controlplane_contract import _populate_tenant

if TYPE_CHECKING:
    import asyncpg
    from taifeng_stores import SqlNamespace


def _mentions(root: object, needle: str) -> list[str]:
    """在对象图里找等于 ``needle`` 的字符串，返回路径；只进容器、dataclass、pydantic 模型与 server 的对象。"""
    found: list[str] = []
    seen: set[int] = set()

    def visit(value: Any, path: str) -> None:
        """深度优先走一遍。"""
        if isinstance(value, str):
            if value == needle:
                found.append(path)
            return
        if id(value) in seen:
            return
        seen.add(id(value))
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
        elif hasattr(value, "model_dump"):
            visit(value.model_dump(), f"{path}<model>")
        elif type(value).__module__.startswith("server.") and hasattr(value, "__dict__"):
            for name, item in vars(value).items():
                visit(item, f"{path}.{name}")

    visit(root, "store")
    return found


def _binding(tenant: str) -> InvocationBinding:
    """一条能力调用绑定（子存储里的数据）。"""
    return InvocationBinding(
        tenant_id=tenant, kind="session", ref_id="s1", user_id="u1", user_epoch=1,
        capability_id="cap", capability_revision=1, package_name="support",
        package_version="1.0.0", package_digest="sha256:" + "0" * 64, entry="triage",
        installation_id="inst", installation_version=1, config_id="cfg", config_revision=1,
        config_digest="d", created_at=1.0)


async def test_erase_tenant_memory_leaves_no_trace() -> None:
    """内存版：删之前对象图里到处是这个租户，删之后一处都不剩；别的租户还在。"""
    store = InMemoryControlPlane()
    for tenant, key in (("t-gone", "aaaaaaaaaaaa"), ("t-keep", "bbbbbbbbbbbb")):
        await _populate_tenant(store, tenant, key)
        await store.binding_store.put(_binding(tenant))
    assert len(_mentions(store, "t-gone")) > 5
    await store.erase_tenant("t-gone")
    assert _mentions(store, "t-gone") == []
    assert len(_mentions(store, "t-keep")) > 5
    assert await store.binding_store.get("t-keep", "session", "s1") is not None


def test_scrub_tenant_patterns() -> None:
    """清理的三条约定：键是租户或以它打头的元组、值带 tenant_id、集合里以它打头的元组。"""

    @dataclasses.dataclass
    class Record:
        """带租户的记录。"""

        tenant_id: str
        n: int

    class Store:
        """各种形状的内存结构。"""

        def __init__(self) -> None:
            """一份两个租户混在一起的数据。"""
            self.by_tenant = {"a": 1, "b": 2}
            self.by_tuple = {("a", "x"): 1, ("b", "x"): 2}
            self.by_id = {1: Record("a", 1), 2: Record("b", 2), 3: {"tenant_id": "a"}}
            self.history = [Record("a", 1), Record("b", 2)]
            self.keys = {("a", "s", 1), ("b", "s", 1)}
            self.nested = {"cfg": {("a", "y"): [Record("a", 3)], ("b", "y"): [Record("b", 3)]}}
            self.loop: list[object] = []
            self.loop.append(self.loop)

    store = Store()
    scrub_tenant([store], "a")
    assert store.by_tenant == {"b": 2}
    assert store.by_tuple == {("b", "x"): 2}
    assert list(store.by_id) == [2]
    assert store.history == [Record("b", 2)]
    assert store.keys == {("b", "s", 1)}
    assert store.nested == {"cfg": {("b", "y"): [Record("b", 3)]}}


def test_delete_order_children_first_and_cycle() -> None:
    """引用别人的表先删；自引用不算；不可延迟的外键成环报错。"""
    tables = {1: "xp_tenant", 2: "xp_user", 3: "xp_item", 4: "xp_unit"}
    edges = [(2, 1), (3, 2), (3, 1), (4, 4), (4, 1)]
    order = delete_order(tables, edges)
    assert order.index("xp_item") < order.index("xp_user") < order.index("xp_tenant")
    assert order.index("xp_unit") < order.index("xp_tenant")
    with pytest.raises(RuntimeError, match="成环"):
        delete_order({1: "a", 2: "b"}, [(1, 2), (2, 1)])


async def _tenant_tables(pool: asyncpg.Pool, namespace: SqlNamespace) -> list[str]:
    """本命名空间里带 tenant_id 的表。"""
    async with pool.acquire() as conn:
        rows = await conn.fetch(
            "SELECT c.relname FROM pg_class c JOIN pg_namespace n ON n.oid = c.relnamespace "
            "JOIN pg_attribute a ON a.attrelid = c.oid AND a.attname = 'tenant_id' "
            "WHERE n.nspname = $1 AND c.relkind = 'r' ORDER BY 1", namespace.schema)
    return [row[0] for row in rows]


async def _counts(pool: asyncpg.Pool, namespace: SqlNamespace, tenant: str) -> dict[str, int]:
    """每张租户表里这个租户的行数（只列非零的）。"""
    counts: dict[str, int] = {}
    async with pool.acquire() as conn:
        for name in await _tenant_tables(pool, namespace):
            table = f'"{namespace.schema}"."{name}"'
            n = await conn.fetchval(f"SELECT count(*) FROM {table} WHERE tenant_id = $1",  # noqa: S608
                                    tenant)
            if n:
                counts[name] = n
    return counts


async def _insert_user_rows(pool: asyncpg.Pool, namespace: SqlNamespace, tenant: str) -> None:
    """直接写一串有外键的行：用户 → 工作台设置、工作台条目。"""
    async with pool.acquire() as conn:
        await conn.execute(
            f"INSERT INTO {namespace.table('user')} (tenant_id, user_id, display_name, "  # noqa: S608
            "created_at, role, status) VALUES ($1, 'u1', '甲', 1.0, 'member', 'active')", tenant)
        await conn.execute(
            f"INSERT INTO {namespace.table('workspace_settings')} (tenant_id, user_id, settings) "  # noqa: S608
            "VALUES ($1, 'u1', '{}'::jsonb)", tenant)
        await conn.execute(
            f"INSERT INTO {namespace.table('workspace_item')} (tenant_id, user_id, item_id, kind, "  # noqa: S608
            "record) VALUES ($1, 'u1', 'i1', 'todo', '{}'::jsonb)", tenant)


async def test_erase_tenant_postgres_clears_every_table(postgres_dsn: str) -> None:
    """Postgres 版：每张带 tenant_id 的表里都没有这个租户的行了；别的租户一行不少。"""
    async with _migrated_schema(postgres_dsn) as (pool, namespace):
        store = PostgresControlPlane(pool, namespace=namespace)
        for tenant, key in (("t-gone", "aaaaaaaaaaaa"), ("t-keep", "bbbbbbbbbbbb")):
            await _populate_tenant(store, tenant, key)
            await _insert_user_rows(pool, namespace, tenant)
        before = await _counts(pool, namespace, "t-gone")
        assert {"xp_tenant", "xp_user", "xp_workspace_item", "xp_session", "xp_audit"} <= set(before)
        keep = await _counts(pool, namespace, "t-keep")
        await store.erase_tenant("t-gone")
        assert await _counts(pool, namespace, "t-gone") == {}
        assert await _counts(pool, namespace, "t-keep") == keep
