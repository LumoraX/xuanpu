"""带迁移集合 ``memory_vector`` 的一次性 Postgres 存储（每个用例一个新 schema、一个运行时角色）。"""

from __future__ import annotations

import secrets
from contextlib import asynccontextmanager
from typing import TYPE_CHECKING

import asyncpg
from taifeng_stores import SqlNamespace

from server.kernel.storage.migrations.runner import apply_postgres
from server.kernel.storage.objectstore.local import LocalObjectStore
from server.kernel.storage.postgres import PostgresStorage

if TYPE_CHECKING:
    from collections.abc import AsyncIterator
    from pathlib import Path


@asynccontextmanager
async def pg_vector_storage(dsn: str,
                            blob_dir: Path) -> AsyncIterator[tuple[PostgresStorage, SqlNamespace]]:
    """建 schema、迁 ``core`` 与 ``memory_vector``、建只有增删改查权限的运行时角色；用完全删。"""
    token = secrets.token_hex(6)
    namespace = SqlNamespace(schema="t_" + token, prefix="xp_")
    role, password = "xp_app_" + token, secrets.token_hex(16)
    admin = await asyncpg.create_pool(dsn, min_size=1, max_size=2)
    async with admin.acquire() as conn:
        await apply_postgres(conn, namespace, ["core", "memory_vector"])
        await conn.execute(
            f"CREATE ROLE \"{role}\" LOGIN PASSWORD '{password}' NOSUPERUSER NOBYPASSRLS")
        await conn.execute(f'GRANT USAGE ON SCHEMA "{namespace.schema}" TO "{role}"')
        await conn.execute(f'GRANT SELECT, INSERT, UPDATE, DELETE ON ALL TABLES IN SCHEMA '
                           f'"{namespace.schema}" TO "{role}"')
        await conn.execute(
            f'GRANT EXECUTE ON FUNCTION {namespace.table("owner_ids")}() TO "{role}"')
    app = await asyncpg.create_pool(dsn, user=role, password=password, min_size=1, max_size=12)
    try:
        yield await PostgresStorage.open(app, namespace, blobs=LocalObjectStore(blob_dir)), namespace
    finally:
        await app.close()
        async with admin.acquire() as conn:
            await conn.execute(f'DROP SCHEMA IF EXISTS "{namespace.schema}" CASCADE')
            await conn.execute(f'DROP ROLE IF EXISTS "{role}"')
        await admin.close()
