"""第一版配置段 ``v1.core``：核心存储（W0b）——文档、事件、全文索引与对象的通用存储。

各线的数据都经 ``Storage`` 端口存进这里；``backend`` 选内存、SQLite（单人自托管）或 Postgres（云服务）。
Postgres 用两个角色：``postgres_dsn`` 是运行时角色（不能是超级用户、不能 ``BYPASSRLS``，行级安全
才起作用），``postgres_migrate_dsn`` 是迁移角色（建表、建 ``owner_ids()`` 函数，要能绕过行级安全）；
没给迁移角色就用运行时的那个（只适合本机试用：行级安全的核对会失败）。
"""

from __future__ import annotations

from pathlib import Path  # noqa: TC003 —— pydantic 运行时解析字段类型
from typing import Literal

from pydantic import Field, model_validator

from server.kernel.config_sections._base import LaneSection


class CoreSection(LaneSection):
    """``v1.core`` 段。

    Attributes:
        backend: 核心存储的后端：``memory``（进程内，重启即丢，只给开发与测试）、``sqlite``、
            ``postgres``。
        sqlite_path: SQLite 库文件的绝对路径；不给则为 ``<data_dir>/core.db``，对象放在库文件旁的
            ``<库名>-blobs/`` 目录。
        postgres_dsn: 运行时角色的连接串（``backend=postgres`` 时必填）。
        postgres_migrate_dsn: 迁移角色的连接串；不给就用 ``postgres_dsn``。
        postgres_schema: 核心表所在的 schema（表名前缀固定 ``xp_``）。
        pool_max_size: 运行时连接池的连接数上限（至少 1）。
        pool_acquire_timeout_seconds: 从连接池取连接最多等几秒，等不到报 ``PoolTimeout``。
    """

    backend: Literal["memory", "sqlite", "postgres"] = "memory"
    sqlite_path: Path | None = None
    postgres_dsn: str | None = None
    postgres_migrate_dsn: str | None = None
    postgres_schema: str = "public"
    pool_max_size: int = Field(default=10, ge=1)
    pool_acquire_timeout_seconds: float = Field(default=10.0, gt=0)

    @model_validator(mode="after")
    def _check(self) -> CoreSection:
        """SQLite 路径要是绝对路径；Postgres 后端必须给运行时连接串。"""
        if self.sqlite_path is not None and not self.sqlite_path.is_absolute():
            raise ValueError("v1.core.sqlite_path 必须是绝对路径")
        if self.backend == "postgres" and not self.postgres_dsn:
            raise ValueError("v1.core.backend 是 postgres 时必须给 postgres_dsn")
        return self

    def sqlite_file(self, data_dir: Path) -> Path:
        """SQLite 库文件的实际位置。"""
        return self.sqlite_path if self.sqlite_path is not None else data_dir / "core.db"

    def blob_dir(self, data_dir: Path) -> Path:
        """SQLite 后端存对象字节的目录：库文件旁的 ``<库名>-blobs/``。"""
        db = self.sqlite_file(data_dir)
        return db.with_name(f"{db.stem}-blobs")

    def migrate_dsn(self) -> str | None:
        """迁移角色的连接串：给了用它，否则用运行时的。"""
        return self.postgres_migrate_dsn or self.postgres_dsn


__all__ = ["CoreSection"]
