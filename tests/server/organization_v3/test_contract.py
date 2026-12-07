"""``OrganizationService`` 跑 ``OrganizationContract`` 契约套件，覆盖内存、SQLite、Postgres 三套存储。"""

from __future__ import annotations

import secrets
from typing import TYPE_CHECKING

import asyncpg
import pytest
from taifeng_stores import SqlNamespace

from server.kernel.owner.directory_memory import MemoryOwnerDirectory
from server.kernel.owner.directory_postgres import PostgresOwnerDirectory
from server.kernel.owner.directory_sqlite import SqliteOwnerDirectory
from server.kernel.storage.memory import MemoryStorage
from server.kernel.storage.migrations.runner import apply_postgres
from server.kernel.storage.sqlite import SqliteStorage
from tests.contracts.organization_suite import OrganizationContract
from tests.server.organization_v3.harness import T0, OrgRig, build_rig

if TYPE_CHECKING:
    from collections.abc import AsyncIterator
    from pathlib import Path

    from server.contexts.organization.api import OrganizationApi


class TestOrganizationServiceContract(OrganizationContract):
    """真实现 ``OrganizationService`` 过 ``OrganizationContract``（内存、SQLite、Postgres）。"""

    _rig: OrgRig

    @pytest.fixture(
        autouse=True,
        params=[
            "memory",
            "sqlite",
            pytest.param("postgres", marks=pytest.mark.postgres),
        ],
    )
    async def _backend(self, request: pytest.FixtureRequest, tmp_path: Path) -> AsyncIterator[None]:
        """按参数初始化三套真实存储与主人目录，预置 ``own_a``、``own_b`` 两位个人主人。"""
        if request.param == "memory":
            self._rig = build_rig(
                storage=MemoryStorage(clock=lambda: T0),
                directory=MemoryOwnerDirectory(),
                with_outbox=False,
            )
            await self._rig.add_person("own_a", "张三")
            await self._rig.add_person("own_b", "李四")
            yield
            return

        if request.param == "sqlite":
            st = await SqliteStorage.open(tmp_path / "core.db", blob_dir=tmp_path / "blobs")
            directory = await SqliteOwnerDirectory.open(tmp_path / "owner.db")
            try:
                self._rig = build_rig(storage=st, directory=directory, with_outbox=False)
                await self._rig.add_person("own_a", "张三")
                await self._rig.add_person("own_b", "李四")
                yield
            finally:
                await directory.close()
                await st.close()
            return

        from tests.contracts.test_storage_postgres import pg_storage

        dsn: str = request.getfixturevalue("postgres_dsn")
        ns = SqlNamespace(schema="t_" + secrets.token_hex(6), prefix="xp_")
        pool = await asyncpg.create_pool(dsn, min_size=1, max_size=4)
        try:
            async with pool.acquire() as conn:
                await apply_postgres(conn, ns, ["owner"])
            directory_pg = PostgresOwnerDirectory(pool, ns)
            async with pg_storage(dsn, tmp_path / "blobs") as (pg, _env):
                self._rig = build_rig(storage=pg, directory=directory_pg, with_outbox=False)
                await self._rig.add_person("own_a", "张三")
                await self._rig.add_person("own_b", "李四")
                yield
        finally:
            async with pool.acquire() as conn:
                await conn.execute(f'DROP SCHEMA IF EXISTS "{ns.schema}" CASCADE')
            await pool.close()

    def make_organization_api(self) -> OrganizationApi:
        """返回当前后端的真实 ``OrganizationService``。"""
        return self._rig.service
