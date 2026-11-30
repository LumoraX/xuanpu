"""控制面表结构的迁移。

脚本随包分发在 ``server/kernel/storage/migrations/controlplane/``（集合 ``controlplane``，
只有 Postgres 方言），执行逻辑在 ``server.kernel.storage.migrations.runner``：一次执行的整批
待迁脚本是一个事务（任何一个失败整批回滚），事务开头取咨询锁，已执行的脚本核对摘要。本模块保留控制面原有的入口
（``load_migrations``、``latest_version``、``apply_migrations``……），都只管 ``controlplane`` 集合。
平台的表不是 taifeng 协议的实现，不属于适配包，所以迁移逻辑在这里另有一份。
"""

from __future__ import annotations

from typing import TYPE_CHECKING

from taifeng_stores import SqlNamespace

from server.kernel.errors import SchemaError
from server.kernel.storage.migrations.runner import (
    LEGACY_SET,
    Migration,
    apply_postgres,
    ledger_has_set_column,
    load_set,
)

if TYPE_CHECKING:
    import asyncpg

_LEDGER = "schema_migrations"

DEFAULT_NAMESPACE = SqlNamespace(schema="public", prefix="xp_")


def load_migrations() -> list[Migration]:
    """读取控制面（集合 ``controlplane``，Postgres 方言）的全部迁移脚本，按版本号升序。"""
    return load_set(LEGACY_SET, "postgres")


def latest_version() -> int:
    """代码要求的表结构版本。"""
    migrations = load_migrations()
    return migrations[-1].version if migrations else 0


async def apply_migrations(
    pool: asyncpg.Pool, namespace: SqlNamespace = DEFAULT_NAMESPACE
) -> list[Migration]:
    """把控制面的表迁移到最新，返回本次实际执行的迁移。"""
    async with pool.acquire() as conn:
        # 经本模块的 load_migrations 取脚本，测试可以替换它来模拟旧版本的库
        return await apply_postgres(
            conn, namespace, [LEGACY_SET], loader=lambda _name: load_migrations()
        )


async def current_version(pool: asyncpg.Pool, namespace: SqlNamespace = DEFAULT_NAMESPACE) -> int:
    """数据库里的表结构版本；从未迁移过返回 0。"""
    ledger = namespace.table(_LEDGER)
    async with pool.acquire() as conn:
        if not await conn.fetchval("SELECT to_regclass($1) IS NOT NULL", ledger):
            return 0
        # 旧台账还没有集合列：里面的记录全是控制面的
        if await ledger_has_set_column(conn, namespace):
            version = await conn.fetchval(
                f"SELECT max(version) FROM {ledger} WHERE migration_set = $1",  # noqa: S608
                LEGACY_SET,
            )
        else:
            version = await conn.fetchval(f"SELECT max(version) FROM {ledger}")  # noqa: S608
    return int(version) if version is not None else 0


async def ensure_current(pool: asyncpg.Pool, namespace: SqlNamespace = DEFAULT_NAMESPACE) -> None:
    """核对表结构版本，落后则报错。只读。"""
    required = latest_version()
    current = await current_version(pool, namespace)
    if current < required:
        raise SchemaError(
            f"控制面表结构版本为 {current}，代码要求 {required}；请先运行 xuanpu migrate"
        )


__all__ = [
    "DEFAULT_NAMESPACE",
    "Migration",
    "SchemaError",
    "apply_migrations",
    "current_version",
    "ensure_current",
    "latest_version",
    "load_migrations",
]
