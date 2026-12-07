"""W4-0a：主人类型支持 ``organization``，三套目录都读出 ``kind`` 列（契约稿第 3.1 节）。

内存、SQLite、Postgres 三份 ``OwnerDirectory`` 各跑一遍：``create_organization`` 建出的主人重读后
``kind == "organization"``，既有个人主人仍是 ``"person"``；会话联查带出的主人也带对 ``kind``。
"""

from __future__ import annotations

import secrets
from datetime import UTC, datetime, timedelta
from typing import TYPE_CHECKING

import asyncpg
import pytest
from taifeng_stores import SqlNamespace

from server.kernel.errors import ConflictError
from server.kernel.owner.directory_memory import MemoryOwnerDirectory
from server.kernel.owner.directory_postgres import PostgresOwnerDirectory
from server.kernel.owner.directory_sqlite import SqliteOwnerDirectory
from server.kernel.owner.domain import AuthSession, Owner
from server.kernel.owner.ports import OwnerProfile
from server.kernel.owner.profiles import Preferences, ProfileStore
from server.kernel.scope import OWNER_LABEL, new_owner_id
from server.kernel.storage.memory import MemoryStorage
from server.kernel.storage.migrations.runner import apply_postgres
from tests.fakes.scope import scope_for

if TYPE_CHECKING:
    from collections.abc import AsyncIterator
    from pathlib import Path

    from server.kernel.owner.directory import OwnerDirectory

T0 = datetime(2026, 12, 6, 9, tzinfo=UTC)


@pytest.fixture(params=["memory", "sqlite", "postgres"])
async def directory(request: pytest.FixtureRequest, tmp_path: Path) -> AsyncIterator[OwnerDirectory]:
    """三套目录：内存、SQLite（临时库文件）、Postgres（独占 schema，用完删掉）。"""
    if request.param == "memory":
        yield MemoryOwnerDirectory()
        return
    if request.param == "sqlite":
        d = await SqliteOwnerDirectory.open(tmp_path / "core.db")
        try:
            yield d
        finally:
            await d.close()
        return
    dsn: str = request.getfixturevalue("postgres_dsn")
    ns = SqlNamespace(schema="t_" + secrets.token_hex(6), prefix="xp_")
    pool = await asyncpg.create_pool(dsn, min_size=1, max_size=4)
    try:
        async with pool.acquire() as conn:
            await apply_postgres(conn, ns, ["owner"])
        yield PostgresOwnerDirectory(pool, ns)
    finally:
        async with pool.acquire() as conn:
            await conn.execute(f'DROP SCHEMA IF EXISTS "{ns.schema}" CASCADE')
        await pool.close()


async def test_create_organization_reads_back_kind(directory: OwnerDirectory) -> None:
    """建组织主人后重读：``kind`` 是 organization、状态 active、创建时间就是 ``now``。"""
    org_id = new_owner_id()
    created = await directory.create_organization(org_id, now=T0)
    assert created == Owner(org_id, "active", T0, None, "organization")
    got = await directory.get_owner(org_id)
    assert got is not None
    assert got.kind == "organization"
    assert got.status == "active"
    assert got.created_at == T0


async def test_person_owner_still_person(directory: OwnerDirectory) -> None:
    """既有的个人主人重读仍是 ``person``。"""
    person = Owner(new_owner_id(), "active", T0)
    await directory.create_owner(person, None)
    got = await directory.get_owner(person.owner_id)
    assert got is not None
    assert got.kind == "person"


async def test_create_organization_twice_conflicts(directory: OwnerDirectory) -> None:
    """同一个 id 再建组织抛 ``ConflictError``。"""
    org_id = new_owner_id()
    await directory.create_organization(org_id, now=T0)
    with pytest.raises(ConflictError):
        await directory.create_organization(org_id, now=T0)


async def test_session_join_carries_kind(directory: OwnerDirectory) -> None:
    """会话联查带出的主人也读 ``kind`` 列（组织主人本不开会话，这里只验目录读列）。"""
    org_id = new_owner_id()
    await directory.create_organization(org_id, now=T0)
    s = AuthSession("h-org", org_id, "web", T0, T0 + timedelta(days=1), T0)
    await directory.create_session(s)
    got = await directory.session("h-org", T0 + timedelta(hours=1))
    assert got is not None
    assert got[1].kind == "organization"


async def test_status_change_and_tombstone_keep_kind(directory: OwnerDirectory) -> None:
    """改状态、立墓碑都不把组织主人改回 ``person``。"""
    org_id = new_owner_id()
    await directory.create_organization(org_id, now=T0)
    await directory.set_status(org_id, "erasing")
    got = await directory.get_owner(org_id)
    assert got is not None
    assert got.kind == "organization"
    await directory.tombstone(org_id, T0)
    got = await directory.get_owner(org_id)
    assert got is not None
    assert (got.status, got.kind) == ("erased", "organization")


def test_owner_profile_defaults_to_person() -> None:
    """``OwnerProfile`` 不写 ``kind`` 时默认 ``person``，第一版的构造方式不变。"""
    profile = OwnerProfile(new_owner_id(), "甲", None, "zh-CN", "Asia/Shanghai")
    assert profile.kind == "person"


async def test_profile_document_kind_roundtrip() -> None:
    """资料文档：个人资料正文不多出 ``kind`` 键（与合并前逐字相同），组织资料读回 ``organization``。"""
    storage = MemoryStorage()
    store = ProfileStore(storage)
    person = scope_for(new_owner_id())
    org = scope_for(new_owner_id())
    async with storage.unit_of_work(person) as uow:
        await store.create(uow, person, OwnerProfile(person.owner_id, "甲", None, "zh-CN",
                                                     "Asia/Shanghai"), Preferences())
    async with storage.unit_of_work(org) as uow:
        await store.create(uow, org, OwnerProfile(org.owner_id, "某组织", None, "zh-CN",
                                                  "Asia/Shanghai", kind="organization"),
                           Preferences())
    doc = await storage.documents.get(person, "owner.profile", "profile")
    assert doc is not None
    assert "kind" not in doc.body
    assert doc.label == OWNER_LABEL
    assert (await store.read(person))[0].kind == "person"
    assert (await store.read(org))[0].kind == "organization"
