"""隔间台账与数据归类标记的文档存储读写（``governance.compartment``、``governance.compartment_note_mark``）。"""

from __future__ import annotations

from datetime import datetime
from typing import TYPE_CHECKING, Any, cast

from server.contexts.governance.compartments.domain.model import (
    COMPARTMENT_COLLECTION,
    NOTE_MARK_COLLECTION,
    NoteMark,
    OriginKind,
)
from server.contexts.governance.compartments_api import CompartmentKind, CompartmentRecord
from server.kernel.federation.ports import BindingId
from server.kernel.scope import OWNER_LABEL, Compartment, OwnerId

if TYPE_CHECKING:
    from server.kernel.scope import Scope
    from server.kernel.storage.ports import Document, DocumentStore, UnitOfWork

_PAGE = 200
_KINDS = frozenset({"organization", "enterprise_account"})
_STATES = frozenset({"active", "exited"})
_ORIGINS = frozenset({"personal_note", "org_cache"})
_MARK_KINDS = frozenset({"vault_file", "memory_assertion", "memory_note", "memory_entity"})


def _opt_time(raw: str | None) -> datetime | None:
    """可选的 ISO 时间还原。"""
    return None if raw is None else datetime.fromisoformat(raw)


def record_to_body(record: CompartmentRecord) -> dict[str, Any]:
    """将 ``CompartmentRecord`` 转为文档 body。"""
    return {
        "realm_id": record.compartment.realm_id,
        "display_name": record.display_name,
        "kind": record.kind,
        "binding_id": str(record.binding_id) if record.binding_id is not None else None,
        "org_owner_id": str(record.org_owner_id) if record.org_owner_id is not None else None,
        "state": record.state,
        "opened_at": record.opened_at.isoformat(),
        "exited_at": None if record.exited_at is None else record.exited_at.isoformat(),
        "cache_purged_at": (
            None if record.cache_purged_at is None else record.cache_purged_at.isoformat()
        ),
    }


def record_from_doc(doc: Document) -> CompartmentRecord:
    """从文档还原 ``CompartmentRecord``；字段损坏直接抛错，不静默兜底。"""
    body = doc.body
    kind = body["kind"]
    state = body["state"]
    if kind not in _KINDS:
        raise ValueError(f"不认识的隔间种类：{kind!r}")
    if state not in _STATES:
        raise ValueError(f"不认识的隔间状态：{state!r}")
    realm_id = str(body["realm_id"])
    raw_binding = body["binding_id"]
    raw_org = body["org_owner_id"]
    return CompartmentRecord(
        compartment=Compartment("realm", realm_id),
        display_name=str(body["display_name"]),
        kind=cast("CompartmentKind", kind),
        binding_id=None if raw_binding is None else BindingId(str(raw_binding)),
        org_owner_id=None if raw_org is None else OwnerId(str(raw_org)),
        state=state,
        opened_at=datetime.fromisoformat(body["opened_at"]),
        exited_at=_opt_time(body["exited_at"]),
        cache_purged_at=_opt_time(body["cache_purged_at"]),
    )


def mark_to_body(mark: NoteMark) -> dict[str, Any]:
    """将归类标记转为文档 body。"""
    return {
        "kind": mark.kind,
        "target_id": mark.target_id,
        "realm_id": mark.realm_id,
        "origin_kind": mark.origin_kind,
        "created_at": mark.created_at.isoformat(),
    }


def mark_from_doc(doc: Document) -> NoteMark:
    """从文档还原归类标记；字段非法直接抛错。"""
    body = doc.body
    kind = body["kind"]
    origin_kind = body["origin_kind"]
    if kind not in _MARK_KINDS:
        raise ValueError(f"不认识的归类目标种类：{kind!r}")
    if origin_kind not in _ORIGINS:
        raise ValueError(f"不认识的归类来源类型：{origin_kind!r}")
    return NoteMark(
        mark_id=doc.id,
        kind=kind,
        target_id=str(body["target_id"]),
        realm_id=str(body["realm_id"]),
        origin_kind=cast("OriginKind", origin_kind),
        created_at=datetime.fromisoformat(body["created_at"]),
    )


async def _all_docs(
    store: DocumentStore,
    scope: Scope,
    collection: str,
    *,
    where: dict[str, Any] | None = None,
) -> list[Document]:
    """按条件翻完某个集合的全部页。"""
    out: list[Document] = []
    after: str | None = None
    while True:
        page = await store.query(scope, collection, where=where, limit=_PAGE, after=after)
        out.extend(page.items)
        if page.next_after is None:
            return out
        after = page.next_after


class CompartmentDocuments:
    """``governance.compartment`` 与 ``governance.compartment_note_mark`` 两个集合的读写。"""

    async def get(
        self,
        store: DocumentStore,
        scope: Scope,
        realm_id: str,
    ) -> tuple[CompartmentRecord, int] | None:
        """按 ``realm_id`` 读一条隔间记录与版本号。"""
        doc = await store.get(scope, COMPARTMENT_COLLECTION, realm_id)
        if doc is None:
            return None
        return record_from_doc(doc), doc.version

    async def list_all(
        self,
        store: DocumentStore,
        scope: Scope,
    ) -> list[CompartmentRecord]:
        """本主人全部隔间记录，按 ``(opened_at, realm_id)`` 正序。"""
        docs = await _all_docs(store, scope, COMPARTMENT_COLLECTION)
        records = [record_from_doc(doc) for doc in docs]
        records.sort(key=lambda r: (r.opened_at, str(r.compartment.realm_id)))
        return records

    async def put(
        self,
        uow: UnitOfWork,
        scope: Scope,
        record: CompartmentRecord,
        *,
        expected_version: int | None,
    ) -> int:
        """写入或按版本更新隔间台账文档。"""
        realm_id = str(record.compartment.realm_id)
        doc = await uow.documents.put(
            scope,
            COMPARTMENT_COLLECTION,
            realm_id,
            record_to_body(record),
            label=OWNER_LABEL,
            expected_version=expected_version,
        )
        return doc.version

    async def get_mark(
        self,
        store: DocumentStore,
        scope: Scope,
        mark_id: str,
    ) -> tuple[NoteMark, int] | None:
        """读一条归类标记与版本号。"""
        doc = await store.get(scope, NOTE_MARK_COLLECTION, mark_id)
        if doc is None:
            return None
        return mark_from_doc(doc), doc.version

    async def put_mark(
        self,
        uow: UnitOfWork,
        scope: Scope,
        mark: NoteMark,
        *,
        expected_version: int | None,
    ) -> int:
        """写入一条归类标记。"""
        doc = await uow.documents.put(
            scope,
            NOTE_MARK_COLLECTION,
            mark.mark_id,
            mark_to_body(mark),
            label=OWNER_LABEL,
            expected_version=expected_version,
        )
        return doc.version

    async def list_marks_in_realm(
        self,
        store: DocumentStore,
        scope: Scope,
        realm_id: str,
    ) -> list[tuple[NoteMark, int]]:
        """列出某个隔间里的全部归类标记与版本号。"""
        docs = await _all_docs(
            store, scope, NOTE_MARK_COLLECTION, where={"realm_id": realm_id}
        )
        return [(mark_from_doc(doc), doc.version) for doc in docs]

    async def delete_mark(
        self,
        uow: UnitOfWork,
        scope: Scope,
        mark_id: str,
        *,
        expected_version: int,
    ) -> None:
        """删掉一条归类标记。"""
        await uow.documents.delete(
            scope, NOTE_MARK_COLLECTION, mark_id, expected_version=expected_version
        )


__all__ = [
    "CompartmentDocuments",
    "mark_from_doc",
    "mark_to_body",
    "record_from_doc",
    "record_to_body",
]
