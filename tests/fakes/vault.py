"""资料库的假实现：文件按主人隔离，每个文件有版本链。"""

from __future__ import annotations

from dataclasses import dataclass
from itertools import count
from typing import TYPE_CHECKING

from server.contexts.vault.api import FileContent, FileRef
from server.contexts.vault.domain.files import normalize_folder, strictest
from server.kernel.errors import NotFoundError
from server.kernel.storage.memory import MemoryStorage
from tests.fakes.docbox import DocBox

if TYPE_CHECKING:
    from server.contexts.vault.api import OriginKind
    from server.kernel.scope import Label, Scope


@dataclass(frozen=True)
class _Version:
    """一个版本：元数据加内容。"""

    ref: FileRef
    data: bytes
    matter_id: str | None
    label: Label


class FakeVault:
    """内存版 ``VaultApi``。"""

    def __init__(self, storage: MemoryStorage | None = None) -> None:
        """可共用存储。"""
        self._files = DocBox(storage or MemoryStorage(), "vault_files")
        self._ids = count(1)

    async def _chain(self, scope: Scope, file_id: str) -> tuple[_Version, ...]:
        """取一个文件的版本链，没有抛 NotFoundError。"""
        chain: tuple[_Version, ...] | None = await self._files.get(scope, file_id)
        if chain is None:
            raise NotFoundError(f"没有文件 {file_id}")
        return chain

    async def store(self, scope: Scope, name: str, data: bytes, content_type: str, *,
                    label: Label, matter_id: str | None = None,
                    file_id: str | None = None, folder: str | None = None,
                    origin_kind: OriginKind | None = None) -> FileRef:
        """给了 ``file_id`` 就加新版本（事项与文件夹沿用旧的，除非重给），否则新建。"""
        del origin_kind
        chain = () if file_id is None else await self._chain(scope, file_id)
        fid = file_id or f"file_{next(self._ids)}"
        if chain and matter_id is None:
            matter_id = chain[-1].matter_id
        next_folder = (
            chain[-1].ref.folder if chain else ""
        ) if folder is None else normalize_folder(folder)
        ref = FileRef(fid, name, len(chain) + 1, content_type, len(data), folder=next_folder)
        await self._files.put(scope, fid, (*chain, _Version(ref, data, matter_id, label)),
                              label=label)
        return ref

    async def get(self, scope: Scope, file_id: str, *,
                  version: int | None = None) -> FileContent:
        """取指定版本，默认最新；标签取各版本合并后最严的（与真资料库同一口径）。"""
        chain = await self._chain(scope, file_id)
        label = strictest(v.label for v in chain)
        for item in chain:
            if item.ref.version == (version or len(chain)):
                return FileContent(item.ref, item.data, label=label)
        raise NotFoundError(f"文件 {file_id} 没有版本 {version}")

    async def versions(self, scope: Scope, file_id: str) -> list[FileRef]:
        """全部版本，旧到新。"""
        return [v.ref for v in await self._chain(scope, file_id)]

    async def list(self, scope: Scope, matter_id: str | None = None) -> list[FileRef]:
        """各文件的最新版；给了事项就只留这件事的。"""
        chains: list[tuple[_Version, ...]] = await self._files.all(scope)
        return [c[-1].ref for c in chains if matter_id is None or c[-1].matter_id == matter_id]
