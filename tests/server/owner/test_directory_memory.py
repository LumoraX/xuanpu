"""内存主人目录过目录契约。"""

from __future__ import annotations

from typing import TYPE_CHECKING

from server.kernel.owner.directory_memory import MemoryOwnerDirectory
from tests.server.owner.directory_suite import DirectoryContract

if TYPE_CHECKING:
    from server.kernel.owner.directory import OwnerDirectory


class TestMemory(DirectoryContract):
    """内存实现。"""

    async def make_directory(self) -> OwnerDirectory:
        """造空目录。"""
        return MemoryOwnerDirectory()

    async def close_directory(self, d: OwnerDirectory) -> None:
        """内存目录无需释放。"""
