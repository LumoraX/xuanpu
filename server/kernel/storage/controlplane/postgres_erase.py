"""Postgres 控制面的「删一个租户」：一个事务里删掉全部带 ``tenant_id`` 的表里这个租户的行。

表不写死：从系统目录里找本命名空间（schema 加前缀）下所有带 ``tenant_id`` 列的表，以后的迁移
加了新表也自动算进来；再按外键排出「先删引用别人的、再删被引用的」的顺序。可延迟的外键在事务开头
设为延迟（提交时才查），不参与排序；不可延迟的外键成环时报错，不硬删。
"""

from __future__ import annotations

from typing import TYPE_CHECKING

if TYPE_CHECKING:
    import asyncpg
    from taifeng_stores import SqlNamespace

_TABLES = """
SELECT c.oid, c.relname
FROM pg_class c
JOIN pg_namespace n ON n.oid = c.relnamespace
JOIN pg_attribute a ON a.attrelid = c.oid AND a.attname = 'tenant_id' AND NOT a.attisdropped
WHERE n.nspname = $1 AND c.relkind IN ('r', 'p') AND starts_with(c.relname, $2)
"""

_FOREIGN_KEYS = """
SELECT con.conrelid AS child, con.confrelid AS parent
FROM pg_constraint con
JOIN pg_namespace n ON n.oid = con.connamespace
WHERE n.nspname = $1 AND con.contype = 'f' AND NOT con.condeferrable
"""


def delete_order(tables: dict[int, str], edges: list[tuple[int, int]]) -> list[str]:
    """子表在前、父表在后的删除顺序；同一层按表名排，结果稳定。

    ``edges`` 是（引用方，被引用方）；自引用与指向集合外的表不参与排序。成环抛 ``RuntimeError``。
    """
    referencing: dict[int, set[int]] = {oid: set() for oid in tables}
    for child, parent in edges:
        if child != parent and child in tables and parent in tables:
            referencing[parent].add(child)
    order: list[str] = []
    remaining = dict(tables)
    while remaining:
        ready = sorted((name, oid) for oid, name in remaining.items()
                       if not referencing[oid] & remaining.keys())
        if not ready:
            raise RuntimeError(f"控制面表之间的外键成环，无法删除租户：{sorted(remaining.values())}")
        for name, oid in ready:
            order.append(name)
            del remaining[oid]
    return order


async def erase_tenant(pool: asyncpg.Pool, namespace: SqlNamespace, tenant_id: str) -> None:
    """一个事务里删掉这个租户在控制面全部表里的行。"""
    async with pool.acquire() as conn, conn.transaction():
        await conn.execute("SET CONSTRAINTS ALL DEFERRED")
        rows = await conn.fetch(_TABLES, namespace.schema, namespace.prefix)
        tables = {row["oid"]: row["relname"] for row in rows}
        edges = [(r["child"], r["parent"])
                 for r in await conn.fetch(_FOREIGN_KEYS, namespace.schema)]
        for relname in delete_order(tables, edges):
            table = namespace.table(relname.removeprefix(namespace.prefix))
            await conn.execute(f"DELETE FROM {table} WHERE tenant_id = $1",  # noqa: S608
                               tenant_id)
