"""Postgres 控制面的「删一个租户」：一个事务里删掉控制面自己的表里这个租户的行。

表不写死：从系统目录里找本命名空间（schema 加前缀）下所有带 ``tenant_id`` 列的表，以后的迁移
加了新表也自动算进来；去掉身份存储与凭据存储自己的表（``server.kernel.owner.identity.tables``，
由它们各自的 ``erase_tenant`` 删）；再按外键排出「先删引用别人的、再删被引用的」的顺序。可延迟的
外键在事务开头设为延迟（提交时才查），不参与排序；不可延迟的外键成环时报错，不硬删。

带 ``tenant_id`` 的表若开了行级安全，删除会被策略悄悄过滤成删不到，所以遇到就报错，不跳过。

不删：对象存储里的文件（业务包归档等）；taifeng 按租户建的状态表（``t<hash>_*``，不带
``tenant_id`` 列、也不在本前缀下）；身份与凭据表。
"""

from __future__ import annotations

from typing import TYPE_CHECKING

import asyncpg

from server.kernel.errors import ConflictError
from server.kernel.owner.identity.tables import CREDENTIAL_TABLES, IDENTITY_TABLES

if TYPE_CHECKING:
    from asyncpg.pool import PoolConnectionProxy
    from taifeng_stores import SqlNamespace

    Connection = asyncpg.Connection | PoolConnectionProxy

TENANT_TABLE = "tenant"
"""租户行所在的表（不带前缀）。"""

_TABLES = """
SELECT c.oid, c.relname, c.relrowsecurity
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


def owned_by_others(namespace: SqlNamespace) -> frozenset[str]:
    """身份存储与凭据存储的表（带前缀）：控制面不删。"""
    return frozenset(namespace.prefix + name for name in (*IDENTITY_TABLES, *CREDENTIAL_TABLES))


async def _control_tables(conn: Connection, namespace: SqlNamespace
                          ) -> tuple[dict[int, str], list[tuple[int, int]]]:
    """控制面自己的带 ``tenant_id`` 的表与外键；有开了行级安全的就报错。"""
    rows = await conn.fetch(_TABLES, namespace.schema, namespace.prefix)
    guarded = sorted(row["relname"] for row in rows if row["relrowsecurity"])
    if guarded:
        raise RuntimeError(f"这些带 tenant_id 的表开了行级安全，删除会被悄悄过滤：{guarded}")
    others = owned_by_others(namespace)
    tables = {row["oid"]: row["relname"] for row in rows if row["relname"] not in others}
    edges = [(r["child"], r["parent"]) for r in await conn.fetch(_FOREIGN_KEYS, namespace.schema)]
    return tables, edges


async def erase_tenant(pool: asyncpg.Pool, namespace: SqlNamespace, tenant_id: str, *,
                       include_tenant_row: bool) -> None:
    """一个事务里删掉这个租户在控制面表里的行；``include_tenant_row`` 决定连租户行一起删。

    删租户行时身份或凭据表还引用着它，抛 ``ConflictError``，整个事务回滚。
    """
    tenant_table = namespace.prefix + TENANT_TABLE
    try:
        async with pool.acquire() as conn, conn.transaction():
            await conn.execute("SET CONSTRAINTS ALL DEFERRED")
            tables, edges = await _control_tables(conn, namespace)
            for relname in delete_order(tables, edges):
                if relname == tenant_table and not include_tenant_row:
                    continue
                table = namespace.table(relname.removeprefix(namespace.prefix))
                await conn.execute(f"DELETE FROM {table} WHERE tenant_id = $1",  # noqa: S608
                                   tenant_id)
    except asyncpg.ForeignKeyViolationError as exc:
        raise ConflictError(f"身份存储里还有租户 {tenant_id!r} 的数据：先删它们，再删租户") from exc
