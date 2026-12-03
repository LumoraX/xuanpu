"""控制面后端 ``postgres``：正式部署。

身份存储与控制面共用同一个连接池与命名空间，表由控制面的迁移建出（``0004_identity``）；表结构
落后时打开就报错，而不是等到第一个请求。
"""

from __future__ import annotations

from typing import TYPE_CHECKING

from server.kernel.errors import ConfigError
from server.kernel.storage.controlplane.backends import Stores, register_control_plane_backend

if TYPE_CHECKING:
    import asyncpg

    from server.kernel.config import PostgresConfig, ServerConfig


async def create_pool(config: PostgresConfig) -> asyncpg.Pool:
    """按连接段建连接池；新建连接与单条语句都有时限，库卡住时报错而不是一直挂着。"""
    import asyncpg

    return await asyncpg.create_pool(
        config.dsn,
        min_size=config.pool_min,
        max_size=config.pool_max,
        timeout=config.connect_timeout_seconds,
        command_timeout=config.command_timeout_seconds,
    )


async def open_postgres(config: ServerConfig) -> Stores:
    """建连接池、查表结构，返回控制面与身份存储；查表失败时先关掉连接池再抛。"""
    from taifeng_stores import SqlNamespace

    from server.kernel.owner.identity.postgres import PostgresIdentityStore
    from server.kernel.storage.controlplane.postgres import PostgresControlPlane

    settings = config.control_plane.postgres
    if settings is None:
        raise ConfigError("control_plane.backend 为 postgres 时必须给出 postgres 段")
    pool = await create_pool(settings)
    namespace = SqlNamespace(schema=settings.schema_name, prefix="xp_")
    store = PostgresControlPlane(pool, namespace=namespace)
    try:
        await store.check_schema()
    except BaseException:
        await pool.close()
        raise
    return Stores(control=store, identity=PostgresIdentityStore(pool, namespace=namespace),
                  close=pool.close)


register_control_plane_backend("postgres", open_postgres)

__all__ = ["create_pool", "open_postgres"]
