"""按集合执行迁移（Postgres 与 SQLite 两种方言）。

脚本放在 ``server/kernel/storage/migrations/<集合>/NNNN_<名字>.{postgres,sqlite}.sql``。
每个集合、每种方言内部号码从 1 连续；同一集合两种方言都有脚本时版本号必须一致。
已执行的脚本核对摘要，台账表的主键是 ``(migration_set, version)``。台账表名由调用方定（``apply_postgres``
的 ``ledger`` 参数，缺省 ``schema_migrations``）：核心存储用自己的 ``core_schema_migrations``，控制面与
核心的两个迁移角色因此互不碰对方的台账。

事务的粒度两种方言不同：

- Postgres：一次 ``apply_postgres`` 的整批（全部集合的全部待执行脚本）是**一个事务**，开头取咨询锁；
  任何一个脚本失败，整批回滚，台账不留半截。旧台账（只有 ``version`` 主键、没有 ``migration_set``
  列）在同一事务里加列、换主键，原有记录归入集合 ``controlplane``。``migration_set`` 列保留缺省值
  ``'controlplane'``：蓝绿发布回滚到旧版本时，旧代码照旧只写 ``version`` 等列，台账照样写得进去。
- SQLite：一个脚本一个事务（DDL 与台账记录同进同退）；中途失败时之前的脚本已经提交。
"""

from __future__ import annotations

import hashlib
import re
import sqlite3
from dataclasses import dataclass
from importlib import resources
from string import Template
from typing import TYPE_CHECKING, Literal

import asyncpg

from server.kernel.errors import SchemaError

if TYPE_CHECKING:
    from collections.abc import Callable, Sequence
    from importlib.abc import Traversable

    import aiosqlite
    from asyncpg.pool import PoolConnectionProxy
    from taifeng_stores import SqlNamespace

    Connection = asyncpg.Connection | PoolConnectionProxy

Dialect = Literal["postgres", "sqlite"]

LEGACY_SET = "controlplane"
"""旧台账里没有集合列，原有记录一律归入这个集合。"""

_SCRIPT_NAME = re.compile(r"^(\d{4})_([a-z0-9_]+)\.(postgres|sqlite)\.sql$")
_LEDGER = "schema_migrations"


@dataclass(frozen=True)
class Migration:
    """一个迁移脚本。"""

    version: int
    name: str
    sql_template: str
    migration_set: str = LEGACY_SET

    @property
    def checksum(self) -> str:
        """脚本模板的摘要（与旧台账的算法相同）。"""
        return hashlib.sha256(self.sql_template.encode("utf-8")).hexdigest()


def _base() -> Traversable:
    """迁移集合所在的资源目录；测试里可替换成临时目录。"""
    return resources.files("server.kernel.storage.migrations")


def all_sets() -> set[str]:
    """现有的全部迁移集合名（含还没有脚本的集合）。"""
    return {
        entry.name
        for entry in _base().iterdir()
        if entry.is_dir() and not entry.name.startswith(("_", "."))
    }


def load_set(name: str, dialect: Dialect) -> list[Migration]:
    """读取一个集合在某种方言下的全部脚本，按版本号升序；号码必须从 1 连续。"""
    directory = _base().joinpath(name)
    if not directory.is_dir():
        raise SchemaError(f"没有迁移集合：{name}")
    found: list[Migration] = []
    for entry in directory.iterdir():
        matched = _SCRIPT_NAME.match(entry.name)
        if matched is not None and matched.group(3) == dialect:
            found.append(
                Migration(int(matched.group(1)), matched.group(2), entry.read_text("utf-8"), name)
            )
    found.sort(key=lambda migration: migration.version)
    versions = [migration.version for migration in found]
    if versions != list(range(1, len(versions) + 1)):
        raise SchemaError(f"迁移集合 {name}（{dialect}）版本号不连续：{versions}")
    return found


def _mismatch(migration: Migration) -> SchemaError:
    """已执行的脚本与台账摘要不符的报错。"""
    return SchemaError(
        f"迁移 {migration.migration_set}/{migration.version:04d} 已执行，但脚本内容与执行时不同"
        "（摘要不符）；已发布的迁移不得修改，请新增迁移脚本"
    )


# ------------------------------------------------------------------ Postgres


def lock_key(namespace: SqlNamespace) -> int:
    """按命名空间派生咨询锁的键。"""
    digest = hashlib.sha256(f"xuanpu:{namespace.schema}.{namespace.prefix}".encode()).digest()
    return int.from_bytes(digest[:8], "big", signed=True)


async def ledger_has_set_column(conn: Connection, namespace: SqlNamespace,
                                ledger: str = _LEDGER) -> bool:
    """台账表（``ledger`` 是不带前缀的表名）是否已有 ``migration_set`` 列（旧台账没有）。"""
    return bool(
        await conn.fetchval(
            "SELECT EXISTS (SELECT 1 FROM information_schema.columns "
            "WHERE table_schema = $1 AND table_name = $2 AND column_name = 'migration_set')",
            namespace.schema,
            namespace.object_name(ledger),
        )
    )


async def _ensure_ledger(conn: Connection, namespace: SqlNamespace,
                         ledger_name: str = _LEDGER) -> None:
    """建台账；旧台账在当前事务里加 ``migration_set`` 列（缺省 ``controlplane``，保留）并把主键换成
    (集合, 版本)。"""
    ledger = namespace.table(ledger_name)
    # schema 已在就不发 CREATE SCHEMA：即使带 IF NOT EXISTS，它也要库级的 CREATE 权限，
    # 而迁移角色通常只在自己的 schema 上有 CREATE（见运维手册「第一版配置」的两个角色）
    exists = await conn.fetchval(
        "SELECT EXISTS (SELECT 1 FROM pg_catalog.pg_namespace WHERE nspname = $1)",
        namespace.schema)
    if not exists:
        await conn.execute(f'CREATE SCHEMA "{namespace.schema}"')
    await conn.execute(
        f"CREATE TABLE IF NOT EXISTS {ledger} ("
        f"migration_set TEXT NOT NULL DEFAULT '{LEGACY_SET}', version INTEGER NOT NULL, "
        "name TEXT NOT NULL, checksum TEXT NOT NULL, "
        "applied_at TIMESTAMPTZ NOT NULL DEFAULT now(), "
        "PRIMARY KEY (migration_set, version))"
    )
    if await ledger_has_set_column(conn, namespace, ledger_name):
        return
    primary_key = await conn.fetchval(
        "SELECT c.conname FROM pg_constraint c WHERE c.conrelid = $1::regclass AND c.contype = 'p'",
        ledger,
    )
    await conn.execute(
        f"ALTER TABLE {ledger} ADD COLUMN migration_set TEXT NOT NULL DEFAULT '{LEGACY_SET}'"
    )
    if primary_key is not None:
        await conn.execute(f'ALTER TABLE {ledger} DROP CONSTRAINT "{primary_key}"')
    await conn.execute(f"ALTER TABLE {ledger} ADD PRIMARY KEY (migration_set, version)")
    # 缺省值 'controlplane' 留着不删：回滚到旧代码时它写台账不带 migration_set（见模块说明）


async def apply_postgres(
    conn: Connection,
    namespace: SqlNamespace,
    sets: Sequence[str],
    *,
    loader: Callable[[str], list[Migration]] | None = None,
    ledger: str = _LEDGER,
) -> list[Migration]:
    """把指定集合的 Postgres 脚本迁到最新，返回本次实际执行的迁移。

    ``ledger`` 是台账的表名（不带前缀）；缺省 ``schema_migrations`` 是控制面的台账，核心存储用自己的
    （见 ``opening.CORE_LEDGER``），这样两个迁移角色各管各的表，互不要求对方表的属主权限。

    整批（``sets`` 里全部集合的全部待执行脚本）在一个事务里，开头取咨询锁；任何一个失败整批回滚。
    ``loader`` 只给测试与旧入口替换读取脚本的方式。
    """
    read = loader or (lambda name: load_set(name, "postgres"))
    ledger_table = namespace.table(ledger)
    executed: list[Migration] = []
    async with conn.transaction():
        await conn.execute("SELECT pg_advisory_xact_lock($1)", lock_key(namespace))
        await _ensure_ledger(conn, namespace, ledger)
        rows = await conn.fetch(f"SELECT migration_set, version, checksum FROM {ledger_table}")  # noqa: S608
        applied = {(str(r["migration_set"]), int(r["version"])): str(r["checksum"]) for r in rows}
        for set_name in sets:
            for migration in read(set_name):
                recorded = applied.get((set_name, migration.version))
                if recorded is not None:
                    if recorded != migration.checksum:
                        raise _mismatch(migration)
                    continue
                await _run_postgres(conn, namespace, migration)
                await conn.execute(
                    f"INSERT INTO {ledger_table} (migration_set, version, name, checksum) "  # noqa: S608
                    "VALUES ($1, $2, $3, $4)",
                    set_name,
                    migration.version,
                    migration.name,
                    migration.checksum,
                )
                executed.append(migration)
    return executed


async def _run_postgres(conn: Connection, namespace: SqlNamespace, migration: Migration) -> None:
    """执行一个 Postgres 脚本，失败包成 ``SchemaError``。"""
    sql = Template(migration.sql_template).substitute(
        schema=namespace.schema, prefix=namespace.prefix
    )
    try:
        await conn.execute(sql)
    except asyncpg.PostgresError as exc:
        raise SchemaError(
            f"迁移 {migration.migration_set}/{migration.version:04d}_{migration.name} "
            f"执行失败：{exc}"
        ) from exc


# ------------------------------------------------------------------ SQLite


def _split_statements(script: str) -> list[str]:
    """把脚本切成逐条语句。

    每读到一个分号就问 SQLite「这是不是一条完整语句」，所以同一行里的多条语句也能切开，
    字符串、注释与触发器体里的分号不会误切。
    """
    statements: list[str] = []
    buffer = ""
    for char in script:
        buffer += char
        if char == ";" and sqlite3.complete_statement(buffer):
            statements.append(buffer)
            buffer = ""
    if buffer.strip():
        statements.append(buffer)
    return statements


async def apply_sqlite(conn: aiosqlite.Connection, sets: Sequence[str]) -> list[Migration]:
    """把指定集合的 SQLite 脚本迁到最新，返回本次实际执行的迁移。

    一次迁移一个事务（SQLite 的 DDL 可回滚）；没有 SQLite 脚本的集合不执行任何东西。
    """
    executed: list[Migration] = []
    await conn.execute(
        f"CREATE TABLE IF NOT EXISTS {_LEDGER} ("
        "migration_set TEXT NOT NULL, version INTEGER NOT NULL, name TEXT NOT NULL, "
        "checksum TEXT NOT NULL, applied_at TEXT NOT NULL DEFAULT CURRENT_TIMESTAMP, "
        "PRIMARY KEY (migration_set, version))"
    )
    cursor = await conn.execute(f"SELECT migration_set, version, checksum FROM {_LEDGER}")  # noqa: S608
    applied = {(str(r[0]), int(r[1])): str(r[2]) for r in await cursor.fetchall()}
    for set_name in sets:
        for migration in load_set(set_name, "sqlite"):
            recorded = applied.get((set_name, migration.version))
            if recorded is not None:
                if recorded != migration.checksum:
                    raise _mismatch(migration)
                continue
            await _run_sqlite(conn, migration)
            executed.append(migration)
    return executed


async def _run_sqlite(conn: aiosqlite.Connection, migration: Migration) -> None:
    """在一个显式事务里执行脚本并记台账；失败回滚并包成 ``SchemaError``。

    显式 ``BEGIN`` 之后驱动不再隐式开事务，所以 DDL 与台账记录同进同退。
    """
    await conn.execute("BEGIN IMMEDIATE")
    try:
        for statement in _split_statements(migration.sql_template):
            await conn.execute(statement)
        await conn.execute(
            f"INSERT INTO {_LEDGER} (migration_set, version, name, checksum) "  # noqa: S608
            "VALUES (?, ?, ?, ?)",
            (migration.migration_set, migration.version, migration.name, migration.checksum),
        )
    except sqlite3.Error as exc:
        await conn.execute("ROLLBACK")
        raise SchemaError(
            f"迁移 {migration.migration_set}/{migration.version:04d}_{migration.name} "
            f"执行失败：{exc}"
        ) from exc
    except BaseException:
        await conn.execute("ROLLBACK")
        raise
    await conn.execute("COMMIT")


__all__ = [
    "LEGACY_SET",
    "Dialect",
    "Migration",
    "all_sets",
    "apply_postgres",
    "apply_sqlite",
    "ledger_has_set_column",
    "load_set",
    "lock_key",
]
