"""资料库上下文的公开协议与值类型（规范第 7.7 节）。"""

from __future__ import annotations

from dataclasses import dataclass
from typing import TYPE_CHECKING, Protocol

if TYPE_CHECKING:
    from server.kernel.scope import Label, Scope


@dataclass(frozen=True)
class FileRef:
    """一个文件的某一版。"""

    id: str
    name: str
    version: int
    content_type: str
    size: int


@dataclass(frozen=True)
class FileContent:
    """一个文件某一版的内容。"""

    ref: FileRef
    data: bytes


class VaultApi(Protocol):
    """资料库的公开入口。"""

    async def store(self, scope: Scope, name: str, data: bytes, content_type: str, *,
                    label: Label, matter_id: str | None = None,
                    file_id: str | None = None) -> FileRef:
        """存一个文件；给了 ``file_id`` 就为它加一个新版本，否则新建。"""
        ...

    async def get(self, scope: Scope, file_id: str, *,
                  version: int | None = None) -> FileContent:
        """取文件内容；不给版本就取最新。"""
        ...

    async def versions(self, scope: Scope, file_id: str) -> list[FileRef]:
        """一个文件的全部版本，旧到新。"""
        ...

    async def list(self, scope: Scope, matter_id: str | None = None) -> list[FileRef]:
        """列文件（各取最新版）；给了事项就只列这件事的。"""
        ...
