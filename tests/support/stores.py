"""控制面存储夹具的登记表（规范第 10 节）。

``tests/server/conftest.py`` 的 ``store`` 与 ``identity_stores`` 夹具按这张表参数化：同一套用例对每个
登记的后端各跑一遍。工厂收到夹具请求（要别的夹具时用 ``request.getfixturevalue``），返回一个异步
上下文管理器，进入时交出同一后端上的（控制面存储，身份存储），退出时清理。

内置 ``memory`` 与 ``postgres``（没有 Postgres 时跳过）；别的后端在 ``tests/support/store_backends/``
下加模块登记。
"""

from __future__ import annotations

import importlib
import pkgutil
import secrets
from contextlib import asynccontextmanager
from typing import TYPE_CHECKING

import asyncpg
from taifeng_stores import SqlNamespace

from server.kernel.owner.identity import InMemoryIdentityStore
from server.kernel.owner.identity.postgres import PostgresIdentityStore
from server.kernel.storage.controlplane import InMemoryControlPlane
from server.kernel.storage.controlplane.postgres import PostgresControlPlane
from server.kernel.storage.controlplane.schema import apply_migrations

if TYPE_CHECKING:
    from collections.abc import AsyncIterator, Callable
    from contextlib import AbstractAsyncContextManager

    import pytest

    from server.kernel.owner.identity import IdentityStore
    from server.kernel.storage.controlplane import ControlPlaneStore

    StorePair = tuple[ControlPlaneStore, IdentityStore]
    StoreFactory = Callable[[pytest.FixtureRequest], AbstractAsyncContextManager[StorePair]]

__all__ = ["migrated_schema", "register_store_fixture", "store_factory", "store_fixture_names"]

_FACTORIES: dict[str, StoreFactory] = {}
_discovered = False


def register_store_fixture(name: str, factory: StoreFactory) -> None:
    """登记一个后端的夹具工厂；同名登记两次抛 ``ValueError``。"""
    if name in _FACTORIES:
        raise ValueError(f"存储夹具 {name!r} 已经登记过")
    _FACTORIES[name] = factory


def _discover() -> None:
    """导入 ``tests/support/store_backends/`` 下的模块，让它们登记自己；只做一次。"""
    global _discovered  # noqa: PLW0603 —— 进程级登记表，只发现一次
    if _discovered:
        return
    _discovered = True
    package = importlib.import_module("tests.support.store_backends")
    for module in sorted(pkgutil.iter_modules(package.__path__), key=lambda m: m.name):
        if not module.name.startswith("_"):
            importlib.import_module(f"{package.__name__}.{module.name}")


def store_fixture_names() -> list[str]:
    """登记的后端名，按登记顺序（内置的在前）。"""
    _discover()
    return list(_FACTORIES)


def store_factory(name: str) -> StoreFactory:
    """后端名对应的夹具工厂；没登记抛 ``KeyError``。"""
    _discover()
    return _FACTORIES[name]


@asynccontextmanager
async def migrated_schema(dsn: str) -> AsyncIterator[tuple[asyncpg.Pool, SqlNamespace]]:
    """一个独占的、已迁移到最新的 schema；用完连同里面的表一起删掉。"""
    pool = await asyncpg.create_pool(dsn, min_size=1, max_size=8)
    namespace = SqlNamespace(schema="t_" + secrets.token_hex(6), prefix="xp_")
    try:
        await apply_migrations(pool, namespace)
        yield pool, namespace
    finally:
        async with pool.acquire() as conn:
            await conn.execute(f'DROP SCHEMA IF EXISTS "{namespace.schema}" CASCADE')
        await pool.close()


@asynccontextmanager
async def _memory(request: pytest.FixtureRequest) -> AsyncIterator[StorePair]:
    """内存控制面；身份存储以它为准判断租户是否存在。"""
    del request
    control = InMemoryControlPlane()
    yield control, InMemoryIdentityStore(control)


@asynccontextmanager
async def _postgres(request: pytest.FixtureRequest) -> AsyncIterator[StorePair]:
    """独占 schema 上的 Postgres 控制面与身份存储；没有 Postgres 时由 ``postgres_dsn`` 跳过。"""
    async with migrated_schema(request.getfixturevalue("postgres_dsn")) as (pool, namespace):
        yield (PostgresControlPlane(pool, namespace=namespace),
               PostgresIdentityStore(pool, namespace=namespace))


register_store_fixture("memory", _memory)
register_store_fixture("postgres", _postgres)
