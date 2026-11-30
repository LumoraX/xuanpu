"""控制面存储夹具 ``sqlite``：单人自托管的 SQLite 控制面（单人存储线 L2）。

每条用例在 ``tmp_path_factory`` 下开一个新库；身份存储是绑在 ``control.legacy``（内嵌的内存控制面）
上的内存实现，与 ``open_sqlite_control_plane`` 的装配一致。
"""

from __future__ import annotations

from contextlib import asynccontextmanager
from typing import TYPE_CHECKING

from server.kernel.owner.identity import InMemoryIdentityStore
from server.kernel.storage.controlplane.sqlite import SqliteControlPlane
from tests.support.stores import register_store_fixture

if TYPE_CHECKING:
    from collections.abc import AsyncIterator

    import pytest

    from tests.support.stores import StorePair


@asynccontextmanager
async def _sqlite(request: pytest.FixtureRequest) -> AsyncIterator[StorePair]:
    """临时目录里的 SQLite 控制面与绑在它 B 层上的内存身份存储；退出时关库。"""
    factory: pytest.TempPathFactory = request.getfixturevalue("tmp_path_factory")
    control = await SqliteControlPlane.open(factory.mktemp("sqlite-plane") / "xuanpu.db")
    try:
        yield control, InMemoryIdentityStore(control.legacy)
    finally:
        await control.close()


register_store_fixture("sqlite", _sqlite)
