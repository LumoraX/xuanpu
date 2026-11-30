"""Postgres 核心存储的部署形态：运维手册里的两个角色、``xuanpu migrate`` 的迁移、连接池取连接的时限。

没有可用的 Postgres 时整组跳过（``postgres_dsn`` 夹具）。两角色的用例按运维手册「第一版配置」里
``v1.core`` 一节的 SQL 原样建角色与默认权限，再用迁移角色迁、用运行时角色打开——手册里的步骤
因此是实际跑过的。
"""

from __future__ import annotations

import asyncio
import secrets
from typing import TYPE_CHECKING
from urllib.parse import urlsplit, urlunsplit

import asyncpg
import pytest

from server.kernel.config_sections import CoreSection
from server.kernel.scope import OWNER_LABEL
from server.kernel.storage.objectstore import LocalObjectStore
from server.kernel.storage.opening import migrate_core, open_core_storage
from server.kernel.storage.postgres import PoolTimeout, PostgresStorage
from tests.contracts.storage_suite import A
from tests.contracts.test_storage_postgres import close_env, open_env

if TYPE_CHECKING:
    from pathlib import Path

pytestmark = pytest.mark.postgres


def _as_role(dsn: str, role: str, password: str) -> str:
    """把连接串里的用户换成 ``role``（主机、端口、库与查询串不变）。"""
    parts = urlsplit(dsn)
    host = parts.netloc.split("@", 1)[1] if "@" in parts.netloc else parts.netloc
    return urlunsplit(parts._replace(netloc=f"{role}:{password}@{host}"))


async def test_two_roles_as_documented(postgres_dsn: str, tmp_path: Path) -> None:
    """按手册建迁移角色与运行时角色、设默认权限；迁移角色迁 core，运行时角色打开并读写。"""
    token = secrets.token_hex(5)
    schema, migrate, app, pw = f"c_{token}", f"xp_mig_{token}", f"xp_run_{token}", "pw"
    admin = await asyncpg.connect(postgres_dsn)
    try:
        for statement in (
            f"CREATE SCHEMA \"{schema}\"",
            f"CREATE ROLE \"{migrate}\" LOGIN PASSWORD '{pw}' BYPASSRLS",
            f"GRANT CREATE, USAGE ON SCHEMA \"{schema}\" TO \"{migrate}\"",
            f"CREATE ROLE \"{app}\" LOGIN PASSWORD '{pw}' NOSUPERUSER NOBYPASSRLS",
            f"GRANT USAGE ON SCHEMA \"{schema}\" TO \"{app}\"",
            f"ALTER DEFAULT PRIVILEGES FOR ROLE \"{migrate}\" IN SCHEMA \"{schema}\" "
            f"GRANT SELECT, INSERT, UPDATE, DELETE ON TABLES TO \"{app}\"",
            f"ALTER DEFAULT PRIVILEGES FOR ROLE \"{migrate}\" IN SCHEMA \"{schema}\" "
            f"GRANT USAGE, SELECT ON SEQUENCES TO \"{app}\"",
            f"ALTER DEFAULT PRIVILEGES FOR ROLE \"{migrate}\" IN SCHEMA \"{schema}\" "
            f"GRANT EXECUTE ON FUNCTIONS TO \"{app}\"",
        ):
            await admin.execute(statement)
        section = CoreSection(backend="postgres", postgres_dsn=_as_role(postgres_dsn, app, pw),
                              postgres_migrate_dsn=_as_role(postgres_dsn, migrate, pw),
                              postgres_schema=schema)
        executed = await migrate_core(section, data_dir=tmp_path, migration_sets=("core",))
        assert [(m.migration_set, m.version) for m in executed] == [("core", 1)]
        async with open_core_storage(section, data_dir=tmp_path, migration_sets=("core",),
                                     objects=LocalObjectStore(tmp_path / "objects")) as storage:
            async with storage.unit_of_work(A) as uow:
                await uow.documents.put(A, "t.x", "1", {"a": 1}, label=OWNER_LABEL,
                                        expected_version=None)
            assert (await storage.documents.get(A, "t.x", "1")) is not None
            assert [o async for o in storage.owners()] == [A.owner_id]
    finally:
        await admin.execute(f'DROP SCHEMA IF EXISTS "{schema}" CASCADE')
        for role in (app, migrate):
            await admin.execute(f'DROP OWNED BY "{role}"')
            await admin.execute(f'DROP ROLE IF EXISTS "{role}"')
        await admin.close()


async def test_exhausted_pool_times_out_clearly(postgres_dsn: str, tmp_path: Path) -> None:
    """连接池一条连接被事务占着：再开事务在时限内报 PoolTimeout，而不是一直挂着。"""
    env = await open_env(postgres_dsn)
    small = await asyncpg.create_pool(postgres_dsn, user=env.role, min_size=1, max_size=1)
    try:
        storage = await PostgresStorage.open(small, env.namespace,
                                             blobs=LocalObjectStore(tmp_path / "b"),
                                             acquire_timeout=0.2)
        async with storage.unit_of_work(A):
            with pytest.raises(PoolTimeout, match="连接池"):
                await asyncio.wait_for(storage.documents.get(A, "t.x", "1"), 5)
    finally:
        await small.close()
        await close_env(env)
