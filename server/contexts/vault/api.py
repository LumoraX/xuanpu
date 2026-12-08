"""资料库上下文的公开协议与值类型（规范第 7.7 节）。"""

from __future__ import annotations

from dataclasses import dataclass
from typing import TYPE_CHECKING, Literal, Protocol

if TYPE_CHECKING:
    from datetime import datetime

    from server.kernel.scope import Label, Scope


@dataclass(frozen=True)
class FileRef:
    """一个文件的某一版。"""

    id: str
    name: str
    version: int
    content_type: str
    size: int
    folder: str = ""
    created_at: datetime | None = None
    by: str | None = None


@dataclass(frozen=True)
class FileContent:
    """一个文件某一版的内容；``label`` 是文件存着的标签（各版本合并后最严的；第 2 波 I1 加，
    没交回为 None，调用方据此按「来路不明」处理）。"""

    ref: FileRef
    data: bytes
    label: Label | None = None


OriginKind = Literal["personal_note", "org_cache"]
"""组织隔间里文件的归属分类：本人笔记（保留并导出）或组织工作缓存（退出清理、不随个人导出）。"""


class VaultApi(Protocol):
    """资料库的公开入口。"""

    async def store(self, scope: Scope, name: str, data: bytes, content_type: str, *,
                    label: Label, matter_id: str | None = None,
                    file_id: str | None = None, folder: str | None = None,
                    origin_kind: OriginKind | None = None) -> FileRef:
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


@dataclass(frozen=True)
class ArtifactInfo:
    """一份成果：某次活的产出，指向资料库里的一个文件版本。"""

    id: str
    file_id: str
    version: int
    name: str
    content_type: str
    job_id: str
    commission_id: str | None
    artisan_id: str
    created_at: datetime
    versions: tuple[FileRef, ...]
    """这个文件的全部版本，旧到新。"""


@dataclass(frozen=True)
class VaultFileInfo:
    """一个文件的概况：最新版、事项、标签、删除时刻、项目下相对文件夹与创建/更新时间及来源。"""

    ref: FileRef
    matter_id: str | None
    label: Label
    deleted_at: datetime | None
    folder: str = ""
    created_at: datetime | None = None
    updated_at: datetime | None = None
    created_by: str | None = None
    updated_by: str | None = None


class VaultArtifacts(Protocol):
    """资料库里与成果有关的入口（工坊用）。"""

    async def store_artifact(self, scope: Scope, name: str, data: bytes, content_type: str, *,
                             label: Label, job_id: str, artisan_id: str,
                             commission_id: str | None,
                             matter_id: str | None = None) -> ArtifactInfo:
        """存一份成果；同一 ``(job_id, name)`` 已存过就原样交回那一份，不加版本。"""
        ...

    async def artifact(self, scope: Scope, artifact_id: str) -> ArtifactInfo:
        """取一份成果；没有抛 ``NotFoundError``。"""
        ...

    async def info(self, scope: Scope, file_id: str) -> VaultFileInfo:
        """取一个文件的概况（含标签）；已删的也给。"""
        ...

    async def discard_job_artifacts(self, scope: Scope, job_id: str) -> int:
        """丢掉一件没成（被取消、失败）的派工留下的成果，返回真删的文件数。

        只由这件派工建的文件整个真删（文档、成果记录、全部 blob，发 ``FileChanged(purged)``）；
        之后又被别人加过版本的文件留着，只删成果记录。没有成果是空操作。
        """
        ...
