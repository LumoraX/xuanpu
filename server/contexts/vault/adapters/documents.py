"""资料库文档的读写：文件与成果两个集合；写只经调用方给的事务。"""

from __future__ import annotations

from dataclasses import dataclass
from datetime import datetime
from typing import TYPE_CHECKING, Any

from server.contexts.vault.domain.files import FileDoc

if TYPE_CHECKING:
    from server.kernel.scope import Label, Scope
    from server.kernel.storage.ports import Document, DocumentStore, Page, UnitOfWork

__all__ = ["ARTIFACTS", "FILES", "ArtifactDoc", "VaultDocuments"]

FILES = "vault.file"
ARTIFACTS = "vault.artifact"

_PAGE = 200


@dataclass(frozen=True)
class ArtifactDoc:
    """成果记录：哪次活、哪位匠人把哪个文件的哪一版交了出来。"""

    id: str
    file_id: str
    version: int
    job_id: str
    name: str
    commission_id: str | None
    artisan_id: str
    created_at: datetime

    def to_body(self) -> dict[str, Any]:
        """转成可存的字典。"""
        return {"file_id": self.file_id, "version": self.version, "job_id": self.job_id,
                "name": self.name, "commission_id": self.commission_id,
                "artisan_id": self.artisan_id, "created_at": self.created_at.isoformat()}

    @classmethod
    def from_doc(cls, doc: Document) -> ArtifactDoc:
        """从存着的文档还原。"""
        b = doc.body
        return cls(doc.id, b["file_id"], b["version"], b["job_id"], b["name"],
                   b["commission_id"], b["artisan_id"], datetime.fromisoformat(b["created_at"]))


async def _all(store: DocumentStore, scope: Scope, collection: str, *,
               where: dict[str, Any]) -> list[Document]:
    """按条件查，翻完所有页。"""
    out: list[Document] = []
    after: str | None = None
    while True:
        page: Page[Document] = await store.query(
            scope, collection, where=where, limit=_PAGE, after=after)
        out.extend(page.items)
        if page.next_after is None:
            return out
        after = page.next_after


class VaultDocuments:
    """资料库两个集合的读写。"""

    async def file(self, store: DocumentStore, scope: Scope,
                   file_id: str) -> tuple[FileDoc, Document] | None:
        """读一个文件与它的文档（含版本号与标签）；没有返回 ``None``。"""
        doc = await store.get(scope, FILES, file_id)
        return None if doc is None else (FileDoc.from_body(doc.id, doc.body), doc)

    async def put_file(self, uow: UnitOfWork, scope: Scope, f: FileDoc, *, label: Label,
                       expected_version: int | None) -> None:
        """新建（``expected_version=None``）或按版本改写一个文件。"""
        await uow.documents.put(scope, FILES, f.id, f.to_body(), label=label,
                                expected_version=expected_version)

    async def delete_file(self, uow: UnitOfWork, scope: Scope, file_id: str, *,
                          expected_version: int) -> None:
        """真删一个文件文档。"""
        await uow.documents.delete(scope, FILES, file_id, expected_version=expected_version)

    async def files(self, store: DocumentStore, scope: Scope, *,
                    matter_id: str | None = None,
                    include_deleted: bool = False) -> list[tuple[FileDoc, Document]]:
        """列文件；给了事项只列这件事的；默认不含已删的。"""
        where: dict[str, Any] = {}
        if matter_id is not None:
            where["matter_id"] = matter_id
        if not include_deleted:
            where["deleted_at"] = None
        docs = await _all(store, scope, FILES, where=where)
        return [(FileDoc.from_body(d.id, d.body), d) for d in docs]

    async def artifact(self, store: DocumentStore, scope: Scope,
                       artifact_id: str) -> ArtifactDoc | None:
        """读一份成果记录；没有返回 ``None``。"""
        doc = await store.get(scope, ARTIFACTS, artifact_id)
        return None if doc is None else ArtifactDoc.from_doc(doc)

    async def artifact_of_job(self, store: DocumentStore, scope: Scope, job_id: str,
                              name: str) -> ArtifactDoc | None:
        """按 ``(job_id, name)`` 找成果记录（幂等用）。"""
        page = await store.query(scope, ARTIFACTS, where={"job_id": job_id, "name": name},
                                 limit=1)
        return ArtifactDoc.from_doc(page.items[0]) if page.items else None

    async def artifacts_of_job(self, store: DocumentStore, scope: Scope,
                               job_id: str) -> list[Document]:
        """一件派工的全部成果记录文档。"""
        return await _all(store, scope, ARTIFACTS, where={"job_id": job_id})

    async def artifacts_of_file(self, store: DocumentStore, scope: Scope,
                                file_id: str) -> list[Document]:
        """一个文件名下的全部成果记录文档。"""
        return await _all(store, scope, ARTIFACTS, where={"file_id": file_id})

    async def put_artifact(self, uow: UnitOfWork, scope: Scope, a: ArtifactDoc, *,
                           label: Label) -> None:
        """新建一份成果记录。"""
        await uow.documents.put(scope, ARTIFACTS, a.id, a.to_body(), label=label,
                                expected_version=None)

    async def delete_artifact(self, uow: UnitOfWork, scope: Scope, doc: Document) -> None:
        """真删一份成果记录。"""
        await uow.documents.delete(scope, ARTIFACTS, doc.id, expected_version=doc.version)
