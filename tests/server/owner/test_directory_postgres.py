"""Postgres 主人目录过目录契约；没有可用的 Postgres 时整组跳过（``postgres_dsn`` 夹具）。"""

from __future__ import annotations

import secrets
from typing import TYPE_CHECKING

import asyncpg
import pytest
from taifeng_stores import SqlNamespace

from server.kernel.owner.directory_postgres import PostgresOwnerDirectory
from server.kernel.storage.migrations.runner import apply_postgres
from tests.server.owner.directory_suite import DirectoryContract

if TYPE_CHECKING:
    from server.kernel.owner.directory import OwnerDirectory


class TestPostgres(DirectoryContract):
    """Postgres 实现：每例一个独占 schema，用完整个删掉。"""

    @pytest.fixture(autouse=True)
    def _dsn(self, postgres_dsn: str) -> None:
        """取库连接串（缺库时这里就跳过）。"""
        self.dsn = postgres_dsn

    async def make_directory(self) -> OwnerDirectory:
        """建独占 schema 并迁 ``owner`` 集合，返回目录。"""
        ns = SqlNamespace(schema="t_" + secrets.token_hex(6), prefix="xp_")
        pool = await asyncpg.create_pool(self.dsn, min_size=1, max_size=8)
        async with pool.acquire() as conn:
            await apply_postgres(conn, ns, ["owner"])
        self.pool, self.ns = pool, ns
        return PostgresOwnerDirectory(pool, ns)

    async def close_directory(self, d: OwnerDirectory) -> None:
        """删 schema、关池。"""
        async with self.pool.acquire() as conn:
            await conn.execute(f'DROP SCHEMA "{self.ns.schema}" CASCADE')
        await self.pool.close()
