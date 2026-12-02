"""生产迁移 0026 对账脚本：在旧形态与转换后形态的台账上核对检查、修正与保护。"""
from __future__ import annotations

import asyncio
import importlib.util
import os
import secrets
import time
from pathlib import Path
from string import Template
from typing import TYPE_CHECKING, Any

import asyncpg
import pytest
from taifeng_stores import SqlNamespace

from server.kernel.storage.controlplane.schema import apply_migrations
from server.kernel.storage.migrations.runner import load_set
from tests.support.postgres import postgres_dsn as postgres_dsn

if TYPE_CHECKING:
    from types import ModuleType

pytestmark = pytest.mark.postgres

ROOT = Path(__file__).resolve().parents[2]
_LEDGER_ROWS = "SELECT migration_set, version, name, checksum FROM {t} ORDER BY 1, 2"


def _load_script() -> ModuleType:
    """按路径导入 deploy/prod/preflight_0026.py（它不是包的一部分）。"""
    spec = importlib.util.spec_from_file_location("preflight_0026", ROOT / "deploy/prod/preflight_0026.py")
    assert spec is not None and spec.loader is not None
    module = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(module)
    return module


preflight = _load_script()


async def _build_production(dsn: str, schema: str, *, converted: bool) -> None:
    """造生产形态的库：0001–0025 + 旧号 26|desktop_handoff（脚本内容即今天的 0027）。"""
    ns = SqlNamespace(schema=schema, prefix="xp_")
    scripts = load_set("controlplane", "postgres")
    conn = await asyncpg.connect(dsn)
    try:
        await conn.execute(f'CREATE SCHEMA "{schema}"')
        ledger = ns.table("schema_migrations")
        if converted:
            await conn.execute(
                f"CREATE TABLE {ledger} (migration_set TEXT NOT NULL DEFAULT 'controlplane', "
                "version INTEGER NOT NULL, name TEXT NOT NULL, checksum TEXT NOT NULL, "
                "applied_at TIMESTAMPTZ NOT NULL DEFAULT now(), PRIMARY KEY (migration_set, version))")
        else:
            await conn.execute(
                f"CREATE TABLE {ledger} (version INTEGER PRIMARY KEY, name TEXT NOT NULL, "
                "checksum TEXT NOT NULL, applied_at TIMESTAMPTZ NOT NULL DEFAULT now())")
        picked = [(m.version, m.name, m) for m in scripts if m.version <= 25]
        picked.append((26, "desktop_handoff", scripts[26]))  # scripts[26] 是 0027_desktop_handoff
        assert scripts[26].name == "desktop_handoff"
        for version, name, migration in picked:
            await conn.execute(Template(migration.sql_template).substitute(schema=schema, prefix="xp_"))
            await conn.execute(
                f"INSERT INTO {ledger} (version, name, checksum) VALUES ($1, $2, $3)",
                version, name, migration.checksum)
    finally:
        await conn.close()


async def _rows(dsn: str, schema: str) -> list[tuple[Any, ...]]:
    """台账的 (集合, 版本, 名, 摘要)；旧形态没有集合列，补 controlplane。"""
    ns = SqlNamespace(schema=schema, prefix="xp_")
    conn = await asyncpg.connect(dsn)
    try:
        table = ns.table("schema_migrations")
        has_set = await conn.fetchval(
            "SELECT count(*) FROM information_schema.columns WHERE table_schema=$1 "
            "AND table_name='xp_schema_migrations' AND column_name='migration_set'", schema)
        select = "migration_set" if has_set else "'controlplane'"
        records = await conn.fetch(
            f"SELECT {select}, version, name, checksum FROM {table} ORDER BY 2")  # noqa: S608
        return [tuple(r.values()) for r in records]
    finally:
        await conn.close()


async def _fresh_rows(dsn: str) -> list[tuple[Any, ...]]:
    """全新 schema 经 apply_migrations 后的台账，作为期望值。"""
    schema = "t_" + secrets.token_hex(6)
    pool = await asyncpg.create_pool(dsn, min_size=1, max_size=1)
    try:
        await apply_migrations(pool, SqlNamespace(schema=schema, prefix="xp_"))
        return await _rows(dsn, schema)
    finally:
        async with pool.acquire() as conn:
            await conn.execute(f'DROP SCHEMA "{schema}" CASCADE')
        await pool.close()


async def _drop(dsn: str, schema: str) -> None:
    """删测试 schema。"""
    conn = await asyncpg.connect(dsn)
    try:
        await conn.execute(f'DROP SCHEMA IF EXISTS "{schema}" CASCADE')
    finally:
        await conn.close()


async def _inspect(dsn: str, schema: str) -> str:
    """连库调 inspect。"""
    conn = await asyncpg.connect(dsn)
    try:
        return str(await preflight.inspect(conn, SqlNamespace(schema=schema, prefix="xp_")))
    finally:
        await conn.close()


def _backup(tmp_path: Path) -> Path:
    """一个刚生成的非空备份文件。"""
    path = tmp_path / "backup.sql"
    path.write_text("-- dump\n")
    return path


@pytest.fixture
def schema(postgres_dsn: str) -> Any:  # noqa: ANN401
    """独占 schema 名，用完删掉。"""
    name = "t_" + secrets.token_hex(6)
    yield name
    asyncio.run(_drop(postgres_dsn, name))


@pytest.mark.parametrize("converted", [False, True], ids=["old_ledger", "converted_ledger"])
def test_reports_and_reconciles_production_ledger(
    postgres_dsn: str, schema: str, tmp_path: Path, capsys: pytest.CaptureFixture[str], converted: bool
) -> None:
    """生产形态（旧台账或 W0b 转换后）被认出，--apply 后台账与全新迁移的库一致。"""
    asyncio.run(_build_production(postgres_dsn, schema, converted=converted))
    base = ["--dsn", postgres_dsn, "--schema", schema]
    assert asyncio.run(_inspect(postgres_dsn, schema)) == "needs_reconcile"
    assert preflight.main(base) == 0  # 只读
    assert "要对账" in capsys.readouterr().out
    assert any(r[1] == 26 and r[2] == "desktop_handoff" for r in asyncio.run(_rows(postgres_dsn, schema)))
    assert preflight.main([*base, "--apply", "--backup", str(_backup(tmp_path))]) == 0
    out = capsys.readouterr().out
    assert "已执行 0026_local_credential" in out
    assert "已执行 0027_desktop_handoff" in out
    assert asyncio.run(_rows(postgres_dsn, schema)) == asyncio.run(_fresh_rows(postgres_dsn))
    assert asyncio.run(_inspect(postgres_dsn, schema)) == "clean"


def test_clean_ledger_untouched(postgres_dsn: str, schema: str, tmp_path: Path) -> None:
    """全新迁移的库是 clean；--apply 不改任何一行。"""
    asyncio.run(_fresh_into(postgres_dsn, schema))
    before = asyncio.run(_rows(postgres_dsn, schema))
    assert asyncio.run(_inspect(postgres_dsn, schema)) == "clean"
    argv = ["--dsn", postgres_dsn, "--schema", schema, "--apply", "--backup", str(_backup(tmp_path))]
    assert preflight.main(argv) == 0
    assert asyncio.run(_rows(postgres_dsn, schema)) == before


async def _fresh_into(dsn: str, schema: str) -> None:
    """把指定 schema 迁到最新。"""
    pool = await asyncpg.create_pool(dsn, min_size=1, max_size=1)
    try:
        await apply_migrations(pool, SqlNamespace(schema=schema, prefix="xp_"))
    finally:
        await pool.close()


def test_apply_requires_fresh_backup(postgres_dsn: str, schema: str, tmp_path: Path) -> None:
    """没给备份、备份不存在、空文件、25 小时前的文件，都非零退出且不改任何行。"""
    asyncio.run(_build_production(postgres_dsn, schema, converted=False))
    before = asyncio.run(_rows(postgres_dsn, schema))
    base = ["--dsn", postgres_dsn, "--schema", schema, "--apply"]
    old = tmp_path / "old.sql"
    old.write_text("-- dump\n")
    stale = time.time() - 25 * 3600
    os.utime(old, (stale, stale))
    future = tmp_path / "future.sql"
    future.write_text("-- dump\n")
    ahead = time.time() + 3600
    os.utime(future, (ahead, ahead))
    empty = tmp_path / "empty.sql"
    empty.write_text("")
    for extra in ([], ["--backup", str(tmp_path / "missing.sql")], ["--backup", str(old)],
                  ["--backup", str(empty)], ["--backup", str(future)]):
        with pytest.raises(SystemExit) as raised:
            preflight.main([*base, *extra])
        assert raised.value.code not in (0, None)
        assert asyncio.run(_rows(postgres_dsn, schema)) == before


def test_dsn_from_environment_is_preferred(monkeypatch: pytest.MonkeyPatch,
                                           capsys: pytest.CaptureFixture[str]) -> None:
    """帮助里推荐环境变量 XUANPU_PREFLIGHT_DSN（--dsn 会出现在 ps 里）；没给连接串时报错点名它。"""
    with pytest.raises(SystemExit):
        preflight.main(["--help"])
    out = capsys.readouterr().out
    assert "XUANPU_PREFLIGHT_DSN" in out and "ps" in out
    monkeypatch.delenv("XUANPU_PREFLIGHT_DSN", raising=False)
    with pytest.raises(SystemExit) as raised:
        preflight.main([])
    assert raised.value.code == 2
    assert "XUANPU_PREFLIGHT_DSN" in capsys.readouterr().err
