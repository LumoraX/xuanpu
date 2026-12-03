"""Postgres 版存储跑存储契约，并补 Postgres 特有的用例（行级安全、排序规则、NUL）。

没有可用的 Postgres 时整组跳过（``postgres_dsn`` 夹具）。每个存储独占一个 schema 与一个运行时
角色：迁移用会话的管理连接（超级用户）执行，存储用一个非超级用户、无 ``BYPASSRLS`` 的角色连接，
这样行级安全才真正起作用（超级用户总是绕过行级安全）。
"""

from __future__ import annotations

import secrets
from contextlib import asynccontextmanager
from dataclasses import dataclass
from typing import TYPE_CHECKING

import asyncpg
import pytest
from taifeng_stores import SqlNamespace

from server.kernel.scope import OWNER_LABEL
from server.kernel.storage.migrations.runner import apply_postgres
from server.kernel.storage.objectstore import LocalObjectStore
from server.kernel.storage.ports import BlobRef, NotFound
from server.kernel.storage.postgres import PostgresStorage, RoleSetupError
from tests.contracts.storage_suite import A, B, StorageContract, put

if TYPE_CHECKING:
    from collections.abc import AsyncIterator
    from pathlib import Path

    from server.kernel.storage.ports import Storage


@dataclass
class PgEnv:
    """一个存储用到的库资源：管理连接池、运行时连接池、命名空间、运行时角色与它的口令。"""

    admin: asyncpg.Pool
    app: asyncpg.Pool
    namespace: SqlNamespace
    role: str
    password: str


async def open_env(dsn: str) -> PgEnv:
    """建独占的 schema 并迁移 ``core``，再建一个只有增删改查权限的运行时角色与它的连接池。"""
    token = secrets.token_hex(6)
    namespace = SqlNamespace(schema="t_" + token, prefix="xp_")
    role, password = "xp_app_" + token, secrets.token_hex(16)
    admin = await asyncpg.create_pool(dsn, min_size=1, max_size=2)
    async with admin.acquire() as conn:
        await apply_postgres(conn, namespace, ["core"])
        await conn.execute(
            f"CREATE ROLE \"{role}\" LOGIN PASSWORD '{password}' NOSUPERUSER NOBYPASSRLS")
        await conn.execute(f'GRANT USAGE ON SCHEMA "{namespace.schema}" TO "{role}"')
        await conn.execute(f'GRANT SELECT, INSERT, UPDATE, DELETE ON ALL TABLES IN SCHEMA '
                           f'"{namespace.schema}" TO "{role}"')
        await conn.execute(
            f'GRANT EXECUTE ON FUNCTION {namespace.table("owner_ids")}() TO "{role}"')
    app = await asyncpg.create_pool(dsn, user=role, password=password, min_size=1, max_size=12)
    return PgEnv(admin, app, namespace, role, password)


async def close_env(env: PgEnv) -> None:
    """关运行时连接池，删 schema 与角色，关管理连接池。"""
    await env.app.close()
    async with env.admin.acquire() as conn:
        await conn.execute(f'DROP SCHEMA IF EXISTS "{env.namespace.schema}" CASCADE')
        await conn.execute(f'DROP ROLE IF EXISTS "{env.role}"')
    await env.admin.close()


@asynccontextmanager
async def pg_storage(dsn: str, blob_dir: Path) -> AsyncIterator[tuple[PostgresStorage, PgEnv]]:
    """一个用完即删的 Postgres 存储。"""
    env = await open_env(dsn)
    try:
        yield await PostgresStorage.open(env.app, env.namespace,
                                         blobs=LocalObjectStore(blob_dir)), env
    finally:
        await close_env(env)


class TestPostgres(StorageContract):
    """``PostgresStorage`` 的契约测试：每个存储一个新 schema、一个新运行时角色。"""

    @pytest.fixture(autouse=True)
    def _pg(self, postgres_dsn: str, tmp_path: Path) -> None:
        """记下连接串与本用例的临时目录（没有 Postgres 时这里就跳过）。"""
        self.dsn = postgres_dsn
        self.tmp = tmp_path
        self.envs: dict[int, PgEnv] = {}

    async def make_storage(self) -> Storage:
        """开一个新存储。"""
        env = await open_env(self.dsn)
        storage = await PostgresStorage.open(
            env.app, env.namespace, blobs=LocalObjectStore(self.tmp / f"blobs-{len(self.envs)}"))
        self.envs[id(storage)] = env
        return storage

    async def close_storage(self, storage: Storage) -> None:
        """删掉这个存储的 schema 与角色。"""
        await close_env(self.envs.pop(id(storage)))


async def test_rls_hides_rows_without_owner_setting(postgres_dsn: str, tmp_path: Path) -> None:
    """运行时角色不声明主人时，直接查表一行都看不到。"""
    async with pg_storage(postgres_dsn, tmp_path) as (storage, env):
        await put(storage, A, "c", "x", {})
        docs = env.namespace.table("documents")
        async with env.app.acquire() as conn:
            assert await conn.fetchval(f"SELECT count(*) FROM {docs}") == 0  # noqa: S608
        async with env.admin.acquire() as conn:  # 超级用户绕过行级安全：数据确实在
            assert await conn.fetchval(f"SELECT count(*) FROM {docs}") == 1  # noqa: S608


async def test_rls_hides_other_owner_even_when_asked_by_id(postgres_dsn: str,
                                                           tmp_path: Path) -> None:
    """声明为 B 时，按 A 的主人与 id 显式去查、去改都碰不到 A 的行；替 A 插入被策略拒绝。"""
    async with pg_storage(postgres_dsn, tmp_path) as (storage, env):
        await put(storage, A, "c", "x", {"v": 1})
        docs = env.namespace.table("documents")
        async with env.app.acquire() as conn, conn.transaction():
            await conn.execute("SELECT set_config('xp.owner_id', $1, true)", B.owner_id)
            assert await conn.fetchval(
                f"SELECT count(*) FROM {docs} WHERE owner_id = $1 AND id = 'x'",  # noqa: S608
                A.owner_id) == 0
            assert await conn.execute(
                f"UPDATE {docs} SET version = 9 WHERE owner_id = $1", A.owner_id  # noqa: S608
            ) == "UPDATE 0"
        with pytest.raises(asyncpg.InsufficientPrivilegeError):
            async with env.app.acquire() as conn, conn.transaction():
                await conn.execute("SELECT set_config('xp.owner_id', $1, true)", B.owner_id)
                await conn.execute(
                    f"INSERT INTO {docs} (owner_id, collection, id, version, body, label, "  # noqa: S608
                    "updated_at) VALUES ($1, 'c', 'y', 1, '{}', '{}', now())", A.owner_id)
        got = await storage.documents.get(A, "c", "x")
        assert got is not None
        assert got.version == 1


async def test_mixed_sort_types_checked_beyond_first_page(postgres_dsn: str,
                                                          tmp_path: Path) -> None:
    """排序字段的混合类型在第二页之后才出现，也要在第一页就报 ValueError。"""
    async with pg_storage(postgres_dsn, tmp_path) as (storage, _):
        for n in range(3):
            await put(storage, A, "c", f"d{n}", {"v": n})
        await put(storage, A, "c", "z", {"v": "str"})
        with pytest.raises(ValueError):
            await storage.documents.query(A, "c", order_by="v", limit=1)


async def test_strings_compare_by_code_point(postgres_dsn: str, tmp_path: Path) -> None:
    """字符串的比较与排序按码位（"B" < "a"），不受库的默认排序规则影响；id 也一样。"""
    async with pg_storage(postgres_dsn, tmp_path) as (storage, _):
        for doc_id, value in [("a", "a"), ("B", "B"), ("b", "b"), ("Z", "Z")]:
            await put(storage, A, "c", doc_id, {"v": value})
        page = await storage.documents.query(A, "c", order_by="v")
        assert [d.id for d in page.items] == ["B", "Z", "a", "b"]
        page = await storage.documents.query(A, "c")
        assert [d.id for d in page.items] == ["B", "Z", "a", "b"]
        page = await storage.documents.query(A, "c", where={"v": {"$lt": "a"}})
        assert [d.id for d in page.items] == ["B", "Z"]
        first = await storage.documents.query(A, "c", order_by="-v", limit=2)
        rest = await storage.documents.query(A, "c", order_by="-v", after=first.next_after)
        assert [d.id for d in [*first.items, *rest.items]] == ["b", "a", "Z", "B"]


async def test_nul_is_rejected_before_reaching_the_database(postgres_dsn: str,
                                                            tmp_path: Path) -> None:
    """含 NUL 的 body 或 id 写入时抛 ValueError，事务没被中止，同一事务里后续的写照常提交。"""
    async with pg_storage(postgres_dsn, tmp_path) as (storage, _):
        async with storage.unit_of_work(A) as uow:
            with pytest.raises(ValueError):
                await uow.documents.put(A, "c", "x", {"v": "a\x00b"}, label=OWNER_LABEL,
                                        expected_version=None)
            with pytest.raises(ValueError):
                await uow.documents.put(A, "c", "x\x00", {}, label=OWNER_LABEL,
                                        expected_version=None)
            await uow.documents.put(A, "c", "ok", {"v": "a\\u0000b"}, label=OWNER_LABEL,
                                    expected_version=None)
        got = await storage.documents.get(A, "c", "ok")
        assert got is not None
        assert got.body == {"v": "a\\u0000b"}  # 字面的反斜杠加 u0000 不是 NUL，照常存


async def test_short_query_like_escapes_wildcards(postgres_dsn: str, tmp_path: Path) -> None:
    """``%`` 与 ``_`` 按字面，不当通配符；空查询抛 ValueError。"""
    async with pg_storage(postgres_dsn, tmp_path) as (storage, _):
        await storage.index.upsert(A, "n", "d1", "涨了5%的预算", fields={})
        await storage.index.upsert(A, "n", "d2", "涨了5x的预算", fields={})
        await storage.index.upsert(A, "n", "d3", "a_b", fields={})
        await storage.index.upsert(A, "n", "d4", "axb", fields={})
        assert [h.id for h in await storage.index.search(A, "n", "5%")] == ["d1"]
        assert [h.id for h in await storage.index.search(A, "n", "a_")] == ["d3"]
        assert [h.id for h in await storage.index.search(A, "n", "预算 5%")] == ["d1"]
        with pytest.raises(ValueError):
            await storage.index.search(A, "n", "   ")


async def test_blob_files_are_flat_and_metadata_is_the_truth(postgres_dsn: str,
                                                             tmp_path: Path) -> None:
    """对象文件平铺在主人目录下；没有元数据行时目录里有文件也读不到；覆盖、删除后旧文件被清掉。"""
    async with pg_storage(postgres_dsn, tmp_path / "blobs") as (storage, _):
        ref = await storage.blobs.put(A, "a/b/c.txt", b"x", content_type="text/plain",
                                      label=OWNER_LABEL)
        owner_dir = tmp_path / "blobs" / "own_a"
        [first] = list(owner_dir.iterdir())
        await storage.blobs.put(A, "a/b/c.txt", b"y", content_type="text/plain",
                                label=OWNER_LABEL)
        [second] = list(owner_dir.iterdir())
        assert second != first
        await storage.blobs.delete(A, ref)
        assert list(owner_dir.iterdir()) == []
        (owner_dir / "orphan").write_bytes(b"leftover")
        with pytest.raises(NotFound):
            await storage.blobs.get(A, BlobRef("orphan", 8, "text/plain"))


async def test_rolled_back_blob_ops_leave_no_stray_files(postgres_dsn: str,
                                                         tmp_path: Path) -> None:
    """回滚的事务里存、覆盖、删对象：磁盘上只剩原来的那个文件。"""
    async with pg_storage(postgres_dsn, tmp_path / "blobs") as (storage, _):
        await storage.blobs.put(A, "k", b"orig", content_type="text/plain", label=OWNER_LABEL)
        owner_dir = tmp_path / "blobs" / "own_a"
        before = sorted(p.name for p in owner_dir.iterdir())
        with pytest.raises(RuntimeError):
            async with storage.unit_of_work(A):
                await storage.blobs.put(A, "k", b"new", content_type="text/plain",
                                        label=OWNER_LABEL)
                await storage.blobs.put(A, "n", b"new", content_type="text/plain",
                                        label=OWNER_LABEL)
                await storage.blobs.delete(A, BlobRef("k", 3, "text/plain"))
                raise RuntimeError("boom")
        assert sorted(p.name for p in owner_dir.iterdir()) == before
        assert await storage.blobs.get(A, BlobRef("k", 4, "text/plain")) == b"orig"


async def test_correct_role_setup_passes_the_check(postgres_dsn: str, tmp_path: Path) -> None:
    """迁移角色（超级用户）是函数属主、运行时角色不绕过行级安全：核对通过，owners() 看得到全部主人。"""
    async with pg_storage(postgres_dsn, tmp_path) as (storage, _):
        await storage.check_roles()
        await put(storage, A, "c", "x", {})
        await put(storage, B, "c", "x", {})
        assert [o async for o in storage.owners()] == [A.owner_id, B.owner_id]


async def test_function_owner_that_cannot_bypass_rls_is_rejected(postgres_dsn: str,
                                                                 tmp_path: Path) -> None:
    """owner_ids() 的属主受行级安全约束时函数悄悄返回空：open 与 owners() 都报 RoleSetupError。"""
    env = await open_env(postgres_dsn)
    migrator = "xp_mig_" + secrets.token_hex(6)
    function = env.namespace.table("owner_ids")
    try:
        async with env.admin.acquire() as conn:
            await conn.execute(f'CREATE ROLE "{migrator}" NOLOGIN NOSUPERUSER NOBYPASSRLS')
            schema = env.namespace.schema  # 像用普通角色跑了迁移：能读表，但受行级安全约束
            await conn.execute(f'GRANT USAGE ON SCHEMA "{schema}" TO "{migrator}"')
            await conn.execute(f'GRANT SELECT ON ALL TABLES IN SCHEMA "{schema}" TO "{migrator}"')
            await conn.execute(f'ALTER FUNCTION {function}() OWNER TO "{migrator}"')
        storage = PostgresStorage(env.app, env.namespace, blobs=LocalObjectStore(tmp_path))
        await put(storage, A, "c", "x", {})
        async with env.app.acquire() as conn:  # 这正是要防的：有数据，函数却返回空、不报错
            assert await conn.fetch(f"SELECT * FROM {function}()") == []  # noqa: S608
        with pytest.raises(RoleSetupError, match=f"{migrator}.*BYPASSRLS"):
            [o async for o in storage.owners()]
        with pytest.raises(RoleSetupError, match=migrator):
            await PostgresStorage.open(env.app, env.namespace, blobs=LocalObjectStore(tmp_path))
    finally:
        await close_env(env)
        admin = await asyncpg.connect(postgres_dsn)
        try:
            await admin.execute(f'DROP ROLE IF EXISTS "{migrator}"')
        finally:
            await admin.close()


async def test_runtime_role_that_bypasses_rls_is_rejected(postgres_dsn: str,
                                                          tmp_path: Path) -> None:
    """连接池用超级用户或有 BYPASSRLS 的角色登录：行级安全形同虚设，open 报 RoleSetupError。"""
    env = await open_env(postgres_dsn)
    try:
        with pytest.raises(RoleSetupError, match="SUPERUSER"):
            await PostgresStorage.open(env.admin, env.namespace,
                                       blobs=LocalObjectStore(tmp_path))
        async with env.admin.acquire() as conn:
            await conn.execute(f'ALTER ROLE "{env.role}" BYPASSRLS')
        with pytest.raises(RoleSetupError, match=f"{env.role}.*BYPASSRLS"):
            await PostgresStorage.open(env.app, env.namespace, blobs=LocalObjectStore(tmp_path))
    finally:
        await close_env(env)
