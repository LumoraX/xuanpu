"""按 ``v1.core.backend`` 打开主人目录，以及迁移集合 ``owner`` 的两份方言脚本。"""

from __future__ import annotations

from datetime import UTC, datetime
from typing import TYPE_CHECKING

import pytest

from server.kernel.config_sections.core import CoreSection
from server.kernel.owner.directory_opening import open_owner_directory
from server.kernel.owner.domain import Owner
from server.kernel.scope import new_owner_id
from server.kernel.storage.migrations.runner import load_set
from server.kernel.storage.sqlite import SqliteStorage

if TYPE_CHECKING:
    from pathlib import Path

T0 = datetime(2026, 12, 1, 9, tzinfo=UTC)


@pytest.mark.parametrize("backend", ["memory", "sqlite"])
async def test_open_by_backend(backend: str, tmp_path: Path) -> None:
    """memory 与 sqlite 两支都能打开目录、建主人、读回；sqlite 与核心存储共用一个库文件。"""
    core = CoreSection(backend=backend)  # type: ignore[arg-type]
    owner = Owner(new_owner_id(), "active", T0)
    storage: SqliteStorage | None = None
    if backend == "sqlite":
        storage = await SqliteStorage.open(
            core.sqlite_file(tmp_path), blob_dir=core.blob_dir(tmp_path),
            migration_sets=["core", "owner"])
    try:
        async with open_owner_directory(core, data_dir=tmp_path) as directory:
            await directory.create_owner(owner, None)
            assert await directory.get_owner(owner.owner_id) == owner
    finally:
        if storage is not None:
            await storage.close()


async def test_sqlite_reopen_keeps_data(tmp_path: Path) -> None:
    """关了再开，数据还在。"""
    core = CoreSection(backend="sqlite")
    owner = Owner(new_owner_id(), "active", T0)
    async with open_owner_directory(core, data_dir=tmp_path) as directory:
        await directory.create_owner(owner, None)
    async with open_owner_directory(core, data_dir=tmp_path) as directory:
        assert await directory.get_owner(owner.owner_id) == owner


def test_migration_set_has_both_dialects() -> None:
    """两种方言各一个脚本，版本都是 1。"""
    assert [m.version for m in load_set("owner", "postgres")] == [1]
    assert [m.version for m in load_set("owner", "sqlite")] == [1]
