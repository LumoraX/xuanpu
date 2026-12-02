"""生产迁移 0026 对账：旧号 ``0026_desktop_handoff`` 改号为 ``0027_desktop_handoff`` 之后的一次性修正。

背景：桌面接力表曾以 ``0026_desktop_handoff`` 单独部署到生产，与主线的 ``0026_local_credential`` 撞号。
直接迁移会因摘要不符报 ``SchemaError``（什么都不改）。本脚本：

- 默认只读：查台账里有没有 ``26|desktop_handoff`` 这一行，报「要对账」或「不用对账」；
- ``--apply --backup <文件>``：要求给出不早于 24 小时的非空备份文件；在一个事务里删掉这一行，
  再交给迁移执行器补跑 ``0026_local_credential`` 与可重跑的 ``0027_desktop_handoff``。

台账两种形态都认：旧形态（``version`` 主键、没有 ``migration_set`` 列）与转换后形态
（有 ``migration_set`` 列，行在集合 ``controlplane``）。已经是 ``26|local_credential`` 的库不碰。

用法（推荐，连接串经环境变量给，不出现在 ``ps`` 里）：
``XUANPU_PREFLIGHT_DSN=<连接串> python deploy/prod/preflight_0026.py [--schema public] [--apply --backup 文件]``。
``--dsn <连接串>`` 仍然可用，但连接串（含口令）会出现在进程列表里，同机其他用户用 ``ps`` 看得见。
这是命令行入口，所以允许从环境变量 ``XUANPU_PREFLIGHT_DSN`` 读连接串。
"""
from __future__ import annotations

import argparse
import asyncio
import os
import sys
import time
from pathlib import Path
from typing import TYPE_CHECKING, Literal

import asyncpg
from taifeng_stores import SqlNamespace

# 独立运行时把仓库根放进导入路径，才能导入 server 包
sys.path.insert(0, str(Path(__file__).resolve().parents[2]))

from server.kernel.storage.controlplane.schema import apply_migrations  # noqa: E402
from server.kernel.storage.migrations.runner import (  # noqa: E402
    LEGACY_SET,
    ledger_has_set_column,
)

if TYPE_CHECKING:
    from collections.abc import Sequence

Verdict = Literal["needs_reconcile", "clean"]

_LEDGER = "schema_migrations"
_OLD_VERSION = 26
_OLD_NAME = "desktop_handoff"
_MAX_BACKUP_AGE = 86400.0
_CLOCK_SKEW = 300.0


async def _ledger_exists(conn: asyncpg.Connection, namespace: SqlNamespace) -> bool:
    """台账表是否存在（从未迁移过的库没有）。"""
    return bool(await conn.fetchval("SELECT to_regclass($1) IS NOT NULL", namespace.table(_LEDGER)))


async def _where(conn: asyncpg.Connection, namespace: SqlNamespace) -> str:
    """定位旧行的条件；转换后形态要再限定集合。"""
    clause = f"version = {_OLD_VERSION} AND name = '{_OLD_NAME}'"
    if await ledger_has_set_column(conn, namespace):
        clause += f" AND migration_set = '{LEGACY_SET}'"
    return clause


async def inspect(conn: asyncpg.Connection, namespace: SqlNamespace) -> Verdict:
    """只读：台账里有 ``26|desktop_handoff`` 这一行就要对账。"""
    if not await _ledger_exists(conn, namespace):
        return "clean"
    where = await _where(conn, namespace)
    found = await conn.fetchval(
        f"SELECT count(*) FROM {namespace.table(_LEDGER)} WHERE {where}")  # noqa: S608
    return "needs_reconcile" if found else "clean"


async def reconcile(conn: asyncpg.Connection, namespace: SqlNamespace) -> bool:
    """在一个事务里删掉 ``26|desktop_handoff`` 行；返回是否删了。"""
    async with conn.transaction():
        if not await _ledger_exists(conn, namespace):
            return False
        where = await _where(conn, namespace)
        status = await conn.execute(
            f"DELETE FROM {namespace.table(_LEDGER)} WHERE {where}")  # noqa: S608
    return status == "DELETE 1"


def check_backup(path: Path | None, *, now: float, max_age_seconds: float = _MAX_BACKUP_AGE) -> None:
    """备份文件必须存在、非空、不早于 ``max_age_seconds``；否则抛 ``SystemExit`` 并说明。"""
    if path is None:
        raise SystemExit("--apply 必须同时给 --backup <备份文件>：先备份，再修正台账")
    if not path.is_file():
        raise SystemExit(f"备份文件不存在：{path}")
    stat = path.stat()
    if stat.st_size == 0:
        raise SystemExit(f"备份文件是空的：{path}")
    if stat.st_mtime - now > _CLOCK_SKEW:
        raise SystemExit(f"备份文件的修改时间在未来（晚于现在超过 {_CLOCK_SKEW:.0f} 秒）：{path}；请核对时钟与文件")
    if now - stat.st_mtime > max_age_seconds:
        raise SystemExit(f"备份文件太旧（超过 {max_age_seconds / 3600:.0f} 小时）：{path}；请重新备份")


async def _run(dsn: str, schema: str, apply: bool) -> int:
    """连库执行检查；``apply`` 时修正并迁到最新。"""
    namespace = SqlNamespace(schema=schema, prefix="xp_")
    conn = await asyncpg.connect(dsn)
    try:
        verdict = await inspect(conn, namespace)
        if verdict == "clean":
            print("不用对账：台账里没有 26|desktop_handoff")
        else:
            print("要对账：台账里有旧号 26|desktop_handoff")
        if not apply:
            return 0
        if verdict == "needs_reconcile":
            if await reconcile(conn, namespace):
                print("已删除台账行 26|desktop_handoff")
            else:
                print("台账行 26|desktop_handoff 已经不在了（可能被并发修正），继续迁移")
    finally:
        await conn.close()
    pool = await asyncpg.create_pool(dsn, min_size=1, max_size=1)
    try:
        executed = await apply_migrations(pool, namespace)
    finally:
        await pool.close()
    for migration in executed:
        print(f"已执行 {migration.version:04d}_{migration.name}")
    if not executed:
        print("没有待执行的迁移")
    return 0


def main(argv: Sequence[str] | None = None) -> int:
    """命令行入口：返回进程退出码。"""
    parser = argparse.ArgumentParser(
        description="生产迁移 0026 对账（默认只读）",
        epilog="连接串推荐经环境变量 XUANPU_PREFLIGHT_DSN 给出："
               "XUANPU_PREFLIGHT_DSN=postgresql://… python deploy/prod/preflight_0026.py")
    parser.add_argument("--dsn", default=os.environ.get("XUANPU_PREFLIGHT_DSN"),
                        help="Postgres 连接串；缺省读环境变量 XUANPU_PREFLIGHT_DSN（推荐用它："
                             "写在命令行上，连接串里的口令会出现在 ps 里）")
    parser.add_argument("--schema", default="public", help="控制面所在 schema，默认 public")
    parser.add_argument("--apply", action="store_true", help="修正台账并迁到最新（须配 --backup）")
    parser.add_argument("--backup", type=Path, default=None, help="不早于 24 小时的备份文件")
    args = parser.parse_args(argv)
    if not args.dsn:
        parser.error("必须设置 XUANPU_PREFLIGHT_DSN（或给 --dsn）")
    if args.apply:
        check_backup(args.backup, now=time.time())  # 先核对备份，再碰库
    return asyncio.run(_run(args.dsn, args.schema, args.apply))


if __name__ == "__main__":
    raise SystemExit(main())
