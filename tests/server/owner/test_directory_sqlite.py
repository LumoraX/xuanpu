"""SQLite 主人目录过目录契约。"""

from __future__ import annotations

from typing import TYPE_CHECKING

import pytest

from server.kernel.owner.directory_sqlite import SqliteOwnerDirectory
from tests.server.owner.directory_suite import DirectoryContract

if TYPE_CHECKING:
    from pathlib import Path

    from server.kernel.owner.directory import OwnerDirectory


class TestSqlite(DirectoryContract):
    """SQLite 实现。"""

    @pytest.fixture(autouse=True)
    def _db_path(self, tmp_path: Path) -> None:
        """每例一个新库文件。"""
        self.path = tmp_path / "core.db"

    async def make_directory(self) -> OwnerDirectory:
        """打开新库。"""
        return await SqliteOwnerDirectory.open(self.path)

    async def close_directory(self, d: OwnerDirectory) -> None:
        """关连接。"""
        assert isinstance(d, SqliteOwnerDirectory)
        await d.close()
