"""控制面后端 ``sqlite``：单人自托管，不需要 Postgres（L2 设计稿第 5.1 节）。

库文件是 ``control_plane.sqlite.resolve(data_dir)``（缺省 ``<data_dir>/xuanpu.db``），与核心存储共用。
身份存储用内存实现，绑在 ``SqliteControlPlane.legacy``（内嵌的内存控制面）上。

旧的按租户名单开的功能（``LEGACY_FEATURES``）的数据在 B 层（内存、不跨重启），所以 SQLite 模式下
任何一项打开都在打开时直接失败，说出是哪一项，而不是让它悄悄丢数据。

``aiosqlite`` 与 ``SqliteControlPlane`` 在打开函数里才导入（后端登记表的约定）。
"""

from __future__ import annotations

from typing import TYPE_CHECKING

from server.kernel.errors import ConfigError
from server.kernel.storage.controlplane.backends import Stores, register_control_plane_backend

if TYPE_CHECKING:
    from server.kernel.config import ServerConfig

LEGACY_FEATURES: tuple[str, ...] = (
    "butler", "knowledge", "connections", "organization", "shared_matters", "handoffs",
    "approvals", "capability_delivery", "durable_execution", "task_triggers", "task_activity",
    "google_contacts",
)
"""SQLite 模式不支持的旧功能（``ServerConfig`` 的分段名，各有 ``enabled``）。"""


def check_legacy_features(config: ServerConfig) -> None:
    """任何一项旧功能的 ``enabled`` 为真就抛 ``ConfigError``，消息里列出全部打开的项。"""
    enabled = [name for name in LEGACY_FEATURES if getattr(config, name).enabled]
    if enabled:
        names = "、".join(enabled)
        fields = "、".join(f"{name}.enabled" for name in enabled)
        raise ConfigError(
            f"SQLite 自托管不支持旧功能 {names}：它们的数据只在内存里、重启即丢。"
            f"请把 {fields} 设为 false，或改用 control_plane.backend=postgres")


async def open_sqlite_control_plane(config: ServerConfig) -> Stores:
    """检查旧功能开关，打开 SQLite 控制面与绑在它 B 层上的内存身份存储。"""
    check_legacy_features(config)
    from server.kernel.owner.identity import InMemoryIdentityStore
    from server.kernel.storage.controlplane.sqlite import SqliteControlPlane

    path = config.control_plane.sqlite.resolve(config.data_dir)
    path.parent.mkdir(parents=True, exist_ok=True)
    control = await SqliteControlPlane.open(path)
    return Stores(control=control, identity=InMemoryIdentityStore(control.legacy),
                  close=control.close)


register_control_plane_backend("sqlite", open_sqlite_control_plane)

__all__ = ["LEGACY_FEATURES", "check_legacy_features", "open_sqlite_control_plane"]
