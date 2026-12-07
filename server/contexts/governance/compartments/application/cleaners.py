"""退出组织隔间时的清理钩子：记忆与资料库的 ``CompartmentCleaner`` 实现（O3）。

只依赖内核 ``Storage`` 端口与公开的 ``governance.compartments_api``，不直接 import ``memory``
或 ``vault`` 的内部实现，保持上下文独立边界（零新增边界违规）。
"""

from __future__ import annotations

from typing import TYPE_CHECKING, Any

from server.contexts.governance.compartments.domain.model import NOTE_MARK_COLLECTION
from server.kernel.storage.ports import BlobRef, NotFound

if TYPE_CHECKING:
    from collections.abc import Callable

    from server.kernel.scope import Compartment, Scope
    from server.kernel.storage.ports import Document, DocumentStore, Storage

_PAGE = 200

_MEM_ENTITIES = "memory.entity"
_MEM_ASSERTIONS = "memory.assertion"
_MEM_REVISIONS = "memory.assertion_revision"
_MEM_NOTES = "memory.note"
_MEM_BATCHES = "memory.import_batch"
_MEM_QUOTA = "memory.quota"
_MEM_QUOTA_ID = "totals"

_NS_ENTITY = "memory.entity"
_NS_ASSERTION = "memory.assertion"
_NS_NOTE = "memory.note"

_VAULT_FILES = "vault.file"
_VAULT_ARTIFACTS = "vault.artifact"


async def _all_docs(
    store: DocumentStore,
    scope: Scope,
    collection: str,
    *,
    where: dict[str, Any] | None = None,
) -> list[Document]:
    """翻页取完一个集合下本主人的全部文档。"""
    out: list[Document] = []
    after: str | None = None
    while True:
        page = await store.query(scope, collection, where=where, limit=_PAGE, after=after)
        out.extend(page.items)
        if page.next_after is None:
            return out
        after = page.next_after


async def _marks_by_id(
    store: DocumentStore,
    scope: Scope,
    realm_id: str,
) -> dict[str, Document]:
    """读取本隔间内的全部归类标记文档，按 ``doc.id`` 建表。"""
    docs = await _all_docs(
        store, scope, NOTE_MARK_COLLECTION, where={"realm_id": realm_id}
    )
    return {doc.id: doc for doc in docs}


def _is_vault_org_cache(doc: Document, mark: Document | None) -> bool:
    """判断组织隔间里一份资料库文件是否属于组织缓存（退出时删除）。"""
    if mark is not None:
        return bool(mark.body.get("origin_kind") == "org_cache")
    if doc.label.trust != "owner":
        return True
    versions = doc.body.get("versions", ())
    return any(
        v.get("artifact_id") is not None or v.get("by") != "owner"
        for v in versions
        if isinstance(v, dict)
    )


def _is_memory_assertion_org_cache(doc: Document, mark: Document | None) -> bool:
    """判断组织隔间里一条断言是否属于组织工作缓存（个人亲口记的笔记断言保留于存储但停用检索）。"""
    if mark is not None:
        return bool(mark.body.get("origin_kind") == "org_cache")
    current = doc.body.get("current", {})
    if isinstance(current, dict) and current.get("source_kind") == "org_cache":
        return True
    return doc.label.trust == "external"


def _is_memory_note_org_cache(doc: Document, mark: Document | None) -> bool:
    """判断组织隔间里一块笔记是否属于组织工作缓存。"""
    if mark is not None:
        return bool(mark.body.get("origin_kind") == "org_cache")
    return doc.label.trust != "owner"


class MemoryCompartmentCleaner:
    """记忆清理器：退出组织隔间时物理删除该隔间的 ``org_cache`` 记忆文档与索引，保留个人笔记。"""

    def __init__(self, storage: Callable[[], Storage]) -> None:
        """注入存储工厂。"""
        self._storage = storage

    async def purge_org_cache(self, scope: Scope, compartment: Compartment) -> int:
        """清理 ``compartment`` 内记忆的组织缓存（断言、笔记、实体与对应索引/配额）。"""
        if compartment.kind != "realm" or compartment.realm_id is None:
            return 0
        storage = self._storage()
        marks = await _marks_by_id(storage.documents, scope, compartment.realm_id)
        purged = 0
        purged += await self._purge_assertions(storage, scope, compartment, marks)
        purged += await self._purge_notes(storage, scope, compartment, marks)
        purged += await self._purge_entities(storage, scope, compartment, marks)
        return purged

    async def _purge_assertions(
        self,
        storage: Storage,
        scope: Scope,
        compartment: Compartment,
        marks: dict[str, Document],
    ) -> int:
        """删除该隔间标为组织缓存的断言及其修订与全文索引。"""
        docs = await _all_docs(storage.documents, scope, _MEM_ASSERTIONS)
        doomed = [
            doc
            for doc in docs
            if doc.label.compartment == compartment
            and _is_memory_assertion_org_cache(doc, marks.get(f"memory_assertion:{doc.id}"))
        ]
        if not doomed:
            return 0
        for doc in doomed:
            await storage.index.remove(scope, _NS_ASSERTION, doc.id)
        async with storage.unit_of_work(scope) as uow:
            for doc in doomed:
                revs = await _all_docs(
                    uow.documents, scope, _MEM_REVISIONS, where={"assertion_id": doc.id}
                )
                for rev in revs:
                    await uow.documents.delete(
                        scope, _MEM_REVISIONS, rev.id, expected_version=rev.version
                    )
                await uow.documents.delete(
                    scope, _MEM_ASSERTIONS, doc.id, expected_version=doc.version
                )
                mark = marks.get(f"memory_assertion:{doc.id}")
                if mark is not None:
                    await uow.documents.delete(
                        scope, NOTE_MARK_COLLECTION, mark.id, expected_version=mark.version
                    )
            await self._decrement_quota(uow, scope, assertions=len(doomed))
        return len(doomed)

    async def _purge_notes(
        self,
        storage: Storage,
        scope: Scope,
        compartment: Compartment,
        marks: dict[str, Document],
    ) -> int:
        """删除该隔间标为组织缓存的笔记块与索引。"""
        docs = await _all_docs(storage.documents, scope, _MEM_NOTES)
        doomed = [
            doc
            for doc in docs
            if doc.label.compartment == compartment
            and _is_memory_note_org_cache(doc, marks.get(f"memory_note:{doc.id}"))
        ]
        if not doomed:
            return 0
        for doc in doomed:
            await storage.index.remove(scope, _NS_NOTE, doc.id)
        async with storage.unit_of_work(scope) as uow:
            for doc in doomed:
                await uow.documents.delete(
                    scope, _MEM_NOTES, doc.id, expected_version=doc.version
                )
                mark = marks.get(f"memory_note:{doc.id}")
                if mark is not None:
                    await uow.documents.delete(
                        scope, NOTE_MARK_COLLECTION, mark.id, expected_version=mark.version
                    )
        return len(doomed)

    async def _purge_entities(
        self,
        storage: Storage,
        scope: Scope,
        compartment: Compartment,
        marks: dict[str, Document],
    ) -> int:
        """删除显式标为 ``org_cache`` 的组织缓存实体与索引。"""
        docs = await _all_docs(storage.documents, scope, _MEM_ENTITIES)
        doomed = [
            doc
            for doc in docs
            if doc.label.compartment == compartment
            and (m := marks.get(f"memory_entity:{doc.id}")) is not None
            and m.body.get("origin_kind") == "org_cache"
        ]
        if not doomed:
            return 0
        for doc in doomed:
            await storage.index.remove(scope, _NS_ENTITY, doc.id)
        async with storage.unit_of_work(scope) as uow:
            for doc in doomed:
                await uow.documents.delete(
                    scope, _MEM_ENTITIES, doc.id, expected_version=doc.version
                )
                mark = marks[f"memory_entity:{doc.id}"]
                await uow.documents.delete(
                    scope, NOTE_MARK_COLLECTION, mark.id, expected_version=mark.version
                )
            await self._decrement_quota(uow, scope, entities=len(doomed))
        return len(doomed)

    @staticmethod
    async def _decrement_quota(
        uow: Any,
        scope: Scope,
        *,
        entities: int = 0,
        assertions: int = 0,
    ) -> None:
        """同步扣减记忆配额文档里的计数（不减成负数）。"""
        quota_doc = await uow.documents.get(scope, _MEM_QUOTA, _MEM_QUOTA_ID)
        if quota_doc is None:
            return
        new_e = max(0, int(quota_doc.body["entities"]) - entities)
        new_a = max(0, int(quota_doc.body["assertions"]) - assertions)
        await uow.documents.put(
            scope,
            _MEM_QUOTA,
            _MEM_QUOTA_ID,
            {"entities": new_e, "assertions": new_a},
            label=quota_doc.label,
            expected_version=quota_doc.version,
        )


class VaultCompartmentCleaner:
    """资料库清理器：退出组织隔间时物理删除该隔间全部 ``org_cache`` 文件、成果记录与二进制对象。"""

    def __init__(self, storage: Callable[[], Storage]) -> None:
        """注入存储工厂。"""
        self._storage = storage

    async def purge_org_cache(self, scope: Scope, compartment: Compartment) -> int:
        """删净该隔间内的组织缓存文件与 blob，保留主人自己的 ``personal_note`` 文件。"""
        if compartment.kind != "realm" or compartment.realm_id is None:
            return 0
        storage = self._storage()
        marks = await _marks_by_id(storage.documents, scope, compartment.realm_id)
        files = await _all_docs(storage.documents, scope, _VAULT_FILES)
        doomed = [
            doc
            for doc in files
            if doc.label.compartment == compartment
            and _is_vault_org_cache(doc, marks.get(f"vault:{doc.id}"))
        ]
        if not doomed:
            return 0
        blobs_to_delete: list[BlobRef] = []
        for doc in doomed:
            arts = await _all_docs(
                storage.documents, scope, _VAULT_ARTIFACTS, where={"file_id": doc.id}
            )
            async with storage.unit_of_work(scope) as uow:
                await uow.documents.delete(
                    scope, _VAULT_FILES, doc.id, expected_version=doc.version
                )
                for art in arts:
                    await uow.documents.delete(
                        scope, _VAULT_ARTIFACTS, art.id, expected_version=art.version
                    )
                mark = marks.get(f"vault:{doc.id}")
                if mark is not None:
                    await uow.documents.delete(
                        scope, NOTE_MARK_COLLECTION, mark.id, expected_version=mark.version
                    )
            for ver in doc.body.get("versions", ()):
                if isinstance(ver, dict):
                    blobs_to_delete.append(
                        BlobRef(
                            str(ver["blob_key"]),
                            int(ver["size"]),
                            str(ver["content_type"]),
                        )
                    )
        for ref in blobs_to_delete:
            try:
                await storage.blobs.delete(scope, ref)
            except NotFound:
                continue
        return len(doomed)


__all__ = ["MemoryCompartmentCleaner", "VaultCompartmentCleaner"]
