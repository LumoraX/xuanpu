"""文件与版本链的纯规则：不碰 IO，只管版本怎么加、标签怎么合、删了的文件能做什么。"""

from __future__ import annotations

from dataclasses import dataclass, replace
from datetime import datetime
from typing import TYPE_CHECKING, Any, Literal

from server.kernel.errors import ConflictError, InvalidRequestError, NotFoundError
from server.kernel.scope import Label

if TYPE_CHECKING:
    from collections.abc import Iterable

_TRUST_ORDER = ("owner", "verified", "inferred", "external")
_SENSITIVITY_ORDER = ("normal", "private", "secret")
_MAX_FOLDER_LEN = 200

By = Literal["owner", "butler", "artisan", "system"]


def normalize_folder(raw: str | None) -> str:
    """规范化项目下的相对文件夹路径（空串表示根目录）；拒绝 ``..``、空段、控制字符与过长路径。"""
    if raw is None:
        return ""
    text = raw.strip().replace("\\", "/").strip("/")
    if not text:
        return ""
    if len(text) > _MAX_FOLDER_LEN:
        raise InvalidRequestError(f"文件夹路径最长 {_MAX_FOLDER_LEN} 字")
    parts: list[str] = []
    for seg in text.split("/"):
        cleaned = seg.strip()
        if not cleaned or cleaned in (".", "..") or any(ord(ch) < 32 for ch in cleaned):
            raise InvalidRequestError("文件夹路径不合法")
        parts.append(cleaned)
    return "/".join(parts)


def strictest(labels: Iterable[Label]) -> Label:
    """合并标签取最严的：trust 外来 > 推断 > 核实 > 主人，sensitivity 机密 > 私密 > 普通。

    隔间取第一个；混了不同隔间抛 ``ValueError``；一个标签都没有也抛 ``ValueError``。
    """
    items = list(labels)
    if not items:
        raise ValueError("strictest 至少要一个标签")
    compartment = items[0].compartment
    if any(item.compartment != compartment for item in items):
        raise ValueError("不能把不同隔间的标签合并")
    trust = max((item.trust for item in items), key=_TRUST_ORDER.index)
    sensitivity = max((item.sensitivity for item in items), key=_SENSITIVITY_ORDER.index)
    return Label(compartment, trust, sensitivity)


@dataclass(frozen=True)
class VersionEntry:
    """文件的一个版本：内容在 blob 里，这里只记元数据。"""

    n: int
    blob_key: str
    size: int
    sha256: str
    content_type: str
    name: str
    by: By
    at: datetime
    job_id: str | None
    artifact_id: str | None

    def to_body(self) -> dict[str, Any]:
        """转成可存的字典。"""
        return {"n": self.n, "blob_key": self.blob_key, "size": self.size,
                "sha256": self.sha256, "content_type": self.content_type, "name": self.name,
                "by": self.by, "at": self.at.isoformat(), "job_id": self.job_id,
                "artifact_id": self.artifact_id}

    @classmethod
    def from_body(cls, body: dict[str, Any]) -> VersionEntry:
        """从存着的字典还原；缺字段直接 ``KeyError``，不补默认。"""
        return cls(n=body["n"], blob_key=body["blob_key"], size=body["size"],
                   sha256=body["sha256"], content_type=body["content_type"], name=body["name"],
                   by=body["by"], at=datetime.fromisoformat(body["at"]), job_id=body["job_id"],
                   artifact_id=body["artifact_id"])


@dataclass(frozen=True)
class FileDoc:
    """一个文件：名字、事项、相对文件夹、当前版本、删除时刻与完整版本链。"""

    id: str
    name: str
    content_type: str
    matter_id: str | None
    current_version: int
    deleted_at: datetime | None
    versions: tuple[VersionEntry, ...]
    folder: str = ""

    @classmethod
    def first(cls, file_id: str, entry: VersionEntry, matter_id: str | None, *,
              folder: str = "") -> FileDoc:
        """由第一个版本建一个新文件。"""
        return cls(file_id, entry.name, entry.content_type, matter_id, entry.n, None, (entry,),
                   folder=normalize_folder(folder))

    @property
    def next_number(self) -> int:
        """下一个版本号。"""
        return len(self.versions) + 1

    def version(self, n: int | None = None) -> VersionEntry:
        """取某一版，不给就取当前版；没有抛 ``NotFoundError``。"""
        want = self.current_version if n is None else n
        for entry in self.versions:
            if entry.n == want:
                return entry
        raise NotFoundError(f"文件 {self.id} 没有版本 {want}")

    def ensure_live(self) -> None:
        """已删的文件不能再改：抛 ``ConflictError``。"""
        if self.deleted_at is not None:
            raise ConflictError(f"文件 {self.id} 已删除，先恢复再改")

    def with_version(self, entry: VersionEntry, matter_id: str | None, *,
                     folder: str | None = None) -> FileDoc:
        """追加一个版本；事项与文件夹沿用旧的，除非重给。"""
        self.ensure_live()
        if entry.n != self.next_number:
            raise ConflictError(f"文件 {self.id} 版本号应为 {self.next_number}，得到 {entry.n}")
        next_folder = self.folder if folder is None else normalize_folder(folder)
        return replace(self, name=entry.name, content_type=entry.content_type,
                       matter_id=self.matter_id if matter_id is None else matter_id,
                       current_version=entry.n, versions=(*self.versions, entry),
                       folder=next_folder)

    def renamed(self, name: str) -> FileDoc:
        """改名：文件名与当前版本的名字一起改，旧版本保留当时的名字。"""
        self.ensure_live()
        current = replace(self.version(), name=name)
        chain = tuple(current if e.n == current.n else e for e in self.versions)
        return replace(self, name=name, versions=chain)

    def moved(self, matter_id: str | None, *, folder: str | None = None) -> FileDoc:
        """换事项或文件夹（``matter_id=None`` 表示不属于任何事项；``folder=None`` 沿用原文件夹）。"""
        self.ensure_live()
        next_folder = self.folder if folder is None else normalize_folder(folder)
        return replace(self, matter_id=matter_id, folder=next_folder)

    def deleted(self, at: datetime) -> FileDoc:
        """标记已删；已删的再删仍抛 ``ConflictError``。"""
        self.ensure_live()
        return replace(self, deleted_at=at)

    def undeleted(self) -> FileDoc:
        """恢复；没删过的抛 ``ConflictError``。"""
        if self.deleted_at is None:
            raise ConflictError(f"文件 {self.id} 没有被删除")
        return replace(self, deleted_at=None)

    def to_body(self) -> dict[str, Any]:
        """转成可存的字典。"""
        return {"name": self.name, "content_type": self.content_type,
                "matter_id": self.matter_id, "folder": self.folder,
                "current_version": self.current_version,
                "deleted_at": None if self.deleted_at is None else self.deleted_at.isoformat(),
                "versions": [v.to_body() for v in self.versions]}

    @classmethod
    def from_body(cls, file_id: str, body: dict[str, Any]) -> FileDoc:
        """从存着的字典还原；旧数据缺 ``folder`` 时按根目录 ``""`` 读回。"""
        deleted = body["deleted_at"]
        return cls(file_id, body["name"], body["content_type"], body["matter_id"],
                   body["current_version"],
                   None if deleted is None else datetime.fromisoformat(deleted),
                   tuple(VersionEntry.from_body(v) for v in body["versions"]),
                   folder=str(body.get("folder") or ""))
