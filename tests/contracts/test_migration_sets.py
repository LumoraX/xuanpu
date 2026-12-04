"""迁移按集合：每个集合各自编号，台账按集合记账，旧台账原样升级。

SQLite 的用例在本机真跑；要 Postgres 的用例没有数据库时跳过。
"""

from __future__ import annotations

import hashlib
import secrets
from typing import TYPE_CHECKING

import aiosqlite
import asyncpg
import pytest
from taifeng_stores import SqlNamespace

from server.kernel.errors import SchemaError
from server.kernel.storage.controlplane.schema import (
    apply_migrations,
    latest_version,
    load_migrations,
)
from server.kernel.storage.migrations import runner
from server.kernel.storage.migrations.runner import (
    all_sets,
    apply_postgres,
    apply_sqlite,
    load_set,
)

if TYPE_CHECKING:
    from collections.abc import AsyncIterator
    from pathlib import Path

EXPECTED_SETS = {
    "controlplane", "core", "owner", "events", "agenda", "connections", "governance",
    "memory", "steward", "workshop", "usage", "notify", "selfhost", "memory_vector",
}  # fmt: skip


def test_expected_sets_exist() -> None:
    """规范列出的集合都在。"""
    assert all_sets() == EXPECTED_SETS


def test_each_set_is_contiguous_per_dialect() -> None:
    """每个集合、每种方言内部版本号从 1 连续。"""
    for name in all_sets():
        for dialect in ("postgres", "sqlite"):
            versions = [m.version for m in load_set(name, dialect)]  # type: ignore[arg-type]
            assert versions == list(range(1, len(versions) + 1)), (name, dialect)


def test_two_dialect_sets_have_same_versions() -> None:
    """两种方言都有脚本的集合，两边版本号必须一致。"""
    for name in all_sets():
        pg, lite = load_set(name, "postgres"), load_set(name, "sqlite")
        if pg and lite:
            assert [m.version for m in pg] == [m.version for m in lite], name


def test_single_dialect_sets_are_declared() -> None:
    """controlplane 只有 Postgres，selfhost 只有 SQLite。"""
    assert load_set("controlplane", "sqlite") == []
    assert load_set("selfhost", "postgres") == []


def test_every_set_has_readme() -> None:
    """每个集合目录都有 README.md。"""
    from importlib import resources

    base = resources.files("server.kernel.storage.migrations")
    for name in all_sets():
        assert base.joinpath(name, "README.md").is_file(), name


def test_legacy_controlplane_scripts_moved_intact() -> None:
    """旧的 40 个脚本原样进了 controlplane 集合（之后接着加了 0041、0042），摘要与旧版一致的算法。"""
    migrations = load_set("controlplane", "postgres")
    assert [m.version for m in migrations] == list(range(1, 43))
    assert all(m.migration_set == "controlplane" for m in migrations)
    assert latest_version() == 42
    assert [m.version for m in load_migrations()] == list(range(1, 43))
    first = migrations[0]
    assert first.checksum == hashlib.sha256(first.sql_template.encode("utf-8")).hexdigest()


def test_unknown_set_is_rejected() -> None:
    """集合名不存在时报错，不返回空。"""
    with pytest.raises(SchemaError, match="没有迁移集合"):
        load_set("nope", "postgres")


# ---------------------------------------------------------------- SQLite（本机真跑）


@pytest.fixture
def sqlite_sets(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    """把 runner 的资源根指向临时目录里的两个测试集合。"""
    for name, scripts in {
        "alpha": {
            "0001_things.sqlite.sql": "CREATE TABLE alpha_things (id INTEGER PRIMARY KEY);",
            "0002_more.sqlite.sql": "ALTER TABLE alpha_things ADD COLUMN note TEXT;",
        },
        "beta": {"0001_other.sqlite.sql": "CREATE TABLE beta_other (id INTEGER PRIMARY KEY);"},
    }.items():
        (tmp_path / name).mkdir()
        for filename, sql in scripts.items():
            (tmp_path / name / filename).write_text(sql, encoding="utf-8")
    monkeypatch.setattr(runner, "_base", lambda: tmp_path)


async def test_apply_sqlite_runs_pending_once(sqlite_sets: None, tmp_path: Path) -> None:
    """SQLite：按集合执行、台账记账，重跑不再执行。"""
    async with aiosqlite.connect(tmp_path / "t.db") as conn:
        done = await apply_sqlite(conn, ["alpha", "beta"])
        assert [(m.migration_set, m.version) for m in done] == [
            ("alpha", 1), ("alpha", 2), ("beta", 1),
        ]  # fmt: skip
        cursor = await conn.execute(
            "SELECT migration_set, version, name FROM schema_migrations ORDER BY 1, 2"
        )
        assert [tuple(r) for r in await cursor.fetchall()] == [
            ("alpha", 1, "things"), ("alpha", 2, "more"), ("beta", 1, "other"),
        ]  # fmt: skip
        await conn.execute("INSERT INTO alpha_things (id, note) VALUES (1, 'x')")
        assert await apply_sqlite(conn, ["alpha", "beta"]) == []


async def test_apply_sqlite_only_requested_sets(sqlite_sets: None, tmp_path: Path) -> None:
    """只跑被点名的集合，之后再点名别的集合补上。"""
    async with aiosqlite.connect(tmp_path / "t.db") as conn:
        assert [m.migration_set for m in await apply_sqlite(conn, ["beta"])] == ["beta"]
        assert [m.version for m in await apply_sqlite(conn, ["alpha", "beta"])] == [1, 2]


async def test_apply_sqlite_checksum_mismatch_raises(sqlite_sets: None, tmp_path: Path) -> None:
    """已执行的脚本被改过：报摘要不符。"""
    async with aiosqlite.connect(tmp_path / "t.db") as conn:
        await apply_sqlite(conn, ["beta"])
        (tmp_path / "beta" / "0001_other.sqlite.sql").write_text(
            "CREATE TABLE beta_other (id INTEGER PRIMARY KEY, x TEXT);", encoding="utf-8"
        )
        with pytest.raises(SchemaError, match="摘要不符"):
            await apply_sqlite(conn, ["beta"])


async def test_apply_sqlite_runs_two_statements_on_one_line(
    sqlite_sets: None, tmp_path: Path
) -> None:
    """同一行里的多条语句各自执行。"""
    (tmp_path / "beta" / "0002_oneline.sqlite.sql").write_text(
        "CREATE TABLE one_a (id INTEGER); CREATE TABLE one_b (id INTEGER);", encoding="utf-8"
    )
    async with aiosqlite.connect(tmp_path / "t.db") as conn:
        await apply_sqlite(conn, ["beta"])
        cursor = await conn.execute("SELECT name FROM sqlite_master WHERE name LIKE 'one_%'")
        assert sorted(r[0] for r in await cursor.fetchall()) == ["one_a", "one_b"]


async def test_apply_sqlite_keeps_semicolons_inside_strings_and_triggers(
    sqlite_sets: None, tmp_path: Path
) -> None:
    """字符串与触发器体里的分号不会把语句切坏。"""
    (tmp_path / "beta" / "0002_trigger.sqlite.sql").write_text(
        "CREATE TABLE log_t (msg TEXT);\n"
        "CREATE TRIGGER trg AFTER INSERT ON beta_other BEGIN "
        "INSERT INTO log_t VALUES ('a;b'); INSERT INTO log_t VALUES ('c'); END;\n",
        encoding="utf-8",
    )
    async with aiosqlite.connect(tmp_path / "t.db") as conn:
        await apply_sqlite(conn, ["beta"])
        await conn.execute("INSERT INTO beta_other (id) VALUES (1)")
        cursor = await conn.execute("SELECT msg FROM log_t ORDER BY rowid")
        assert [r[0] for r in await cursor.fetchall()] == ["a;b", "c"]


async def test_apply_sqlite_failure_rolls_back(sqlite_sets: None, tmp_path: Path) -> None:
    """第一条语句已成功、第二条失败：整个迁移回滚，第一条建的表不存在，台账不记。"""
    (tmp_path / "beta" / "0002_bad.sqlite.sql").write_text(
        "CREATE TABLE beta_ok (id INTEGER);\nINSERT INTO no_such_table VALUES (1);\n",
        encoding="utf-8",
    )
    async with aiosqlite.connect(tmp_path / "t.db") as conn:
        with pytest.raises(SchemaError, match="0002_bad"):
            await apply_sqlite(conn, ["beta"])
        cursor = await conn.execute("SELECT version FROM schema_migrations")
        assert [r[0] for r in await cursor.fetchall()] == [1]
        cursor = await conn.execute("SELECT name FROM sqlite_master WHERE name = 'beta_ok'")
        assert await cursor.fetchall() == []


async def test_apply_sqlite_rejects_set_without_sqlite_scripts(tmp_path: Path) -> None:
    """点名只有 Postgres 的集合给 SQLite：空集合照常返回空，未知集合报错。"""
    async with aiosqlite.connect(tmp_path / "t.db") as conn:
        assert await apply_sqlite(conn, ["controlplane"]) == []
        with pytest.raises(SchemaError, match="没有迁移集合"):
            await apply_sqlite(conn, ["nope"])


# ---------------------------------------------------------------- Postgres（无数据库跳过）


@pytest.fixture
async def pg_blank(postgres_dsn: str) -> AsyncIterator[tuple[asyncpg.Pool, SqlNamespace]]:
    """一个独占的空 schema；用完删掉。"""
    pool = await asyncpg.create_pool(postgres_dsn, min_size=1, max_size=4)
    namespace = SqlNamespace(schema="t_" + secrets.token_hex(6), prefix="xp_")
    try:
        yield pool, namespace
    finally:
        async with pool.acquire() as conn:
            await conn.execute(f'DROP SCHEMA IF EXISTS "{namespace.schema}" CASCADE')
        await pool.close()


async def _build_legacy_ledger(pool: asyncpg.Pool, namespace: SqlNamespace) -> None:
    """按旧 schema.py 的做法建旧台账（无 migration_set 列）并执行全部旧脚本。"""
    from string import Template

    ledger = namespace.table("schema_migrations")
    async with pool.acquire() as conn, conn.transaction():
        await conn.execute(f'CREATE SCHEMA IF NOT EXISTS "{namespace.schema}"')
        await conn.execute(
            f"CREATE TABLE {ledger} ("
            "version INTEGER PRIMARY KEY, name TEXT NOT NULL, checksum TEXT NOT NULL, "
            "applied_at TIMESTAMPTZ NOT NULL DEFAULT now())"
        )
        for m in load_set("controlplane", "postgres"):
            sql = Template(m.sql_template).substitute(
                schema=namespace.schema, prefix=namespace.prefix
            )
            await conn.execute(sql)
            await conn.execute(
                f"INSERT INTO {ledger} (version, name, checksum) VALUES ($1, $2, $3)",  # noqa: S608
                m.version, m.name, m.checksum,
            )  # fmt: skip


async def test_legacy_ledger_upgrades_without_rerun(
    pg_blank: tuple[asyncpg.Pool, SqlNamespace],
) -> None:
    """旧台账（无 migration_set 列）升级后认出已执行的脚本，不重跑。"""
    pool, namespace = pg_blank
    await _build_legacy_ledger(pool, namespace)
    async with pool.acquire() as conn:
        assert await apply_postgres(conn, namespace, ["controlplane"]) == []
        rows = await conn.fetch(
            f"SELECT migration_set, version FROM {namespace.table('schema_migrations')}"  # noqa: S608
        )
    assert {(r["migration_set"], r["version"]) for r in rows} == {
        ("controlplane", v) for v in range(1, 43)
    }


async def test_checksum_mismatch_raises(pg_blank: tuple[asyncpg.Pool, SqlNamespace]) -> None:
    """台账里的摘要与脚本不符：拒绝。"""
    pool, namespace = pg_blank
    await apply_migrations(pool, namespace)
    ledger = namespace.table("schema_migrations")
    async with pool.acquire() as conn:
        await conn.execute(f"UPDATE {ledger} SET checksum = 'bad' WHERE version = 1")  # noqa: S608
        with pytest.raises(SchemaError, match="摘要不符"):
            await apply_postgres(conn, namespace, ["controlplane"])


async def test_apply_is_idempotent(pg_blank: tuple[asyncpg.Pool, SqlNamespace]) -> None:
    """新库全量迁移一次，再跑不执行任何脚本。"""
    pool, namespace = pg_blank
    assert len(await apply_migrations(pool, namespace)) == 42
    assert await apply_migrations(pool, namespace) == []


async def _old_code_insert(conn: asyncpg.Connection, namespace: SqlNamespace) -> str | None:
    """模拟回滚到旧代码：写台账只带 version、name、checksum，交回这行的集合名。"""
    ledger = namespace.table("schema_migrations")
    await conn.execute(
        f"INSERT INTO {ledger} (version, name, checksum) VALUES (999, 'old', 'x')")  # noqa: S608
    value = await conn.fetchval(
        f"SELECT migration_set FROM {ledger} WHERE version = 999")  # noqa: S608
    return None if value is None else str(value)


async def test_ledger_keeps_controlplane_default_for_rollback(
    pg_blank: tuple[asyncpg.Pool, SqlNamespace],
) -> None:
    """升级过的旧台账与新建的台账，migration_set 都保留缺省 'controlplane'：旧代码照样写得进。"""
    pool, namespace = pg_blank
    await _build_legacy_ledger(pool, namespace)
    async with pool.acquire() as conn:
        await apply_postgres(conn, namespace, ["controlplane"])
        assert await _old_code_insert(conn, namespace) == "controlplane"
    fresh = SqlNamespace(schema="t_" + secrets.token_hex(6), prefix="xp_")
    async with pool.acquire() as conn:
        try:
            await apply_postgres(conn, fresh, ["core"])
            assert await _old_code_insert(conn, fresh) == "controlplane"
        finally:
            await conn.execute(f'DROP SCHEMA IF EXISTS "{fresh.schema}" CASCADE')


async def test_batch_is_one_transaction(pg_blank: tuple[asyncpg.Pool, SqlNamespace]) -> None:
    """Postgres 上整批一个事务：后一个集合的脚本失败，前一个集合已执行的也回滚，台账不留半截。"""
    pool, namespace = pg_blank
    broken = runner.Migration(1, "broken", "SELECT * FROM no_such_table;", "agenda")

    def loader(name: str) -> list[runner.Migration]:
        """core 照常，agenda 换成一个必然失败的脚本。"""
        return [broken] if name == "agenda" else load_set(name, "postgres")

    async with pool.acquire() as conn:
        with pytest.raises(SchemaError, match="agenda/0001"):
            await apply_postgres(conn, namespace, ["core", "agenda"], loader=loader)
        assert await conn.fetchval("SELECT to_regclass($1)",
                                   namespace.table("documents")) is None
