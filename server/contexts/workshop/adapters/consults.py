"""会诊文档（集合 ``workshop.consult``）的读写：会诊、它带出的派工与事件同一事务写（同 ``jobs.py``）。"""

from __future__ import annotations

from typing import TYPE_CHECKING, Any

from server.contexts.workshop.adapters.jobs import JOBS
from server.contexts.workshop.domain.consult import Consult

if TYPE_CHECKING:
    from collections.abc import Sequence

    from pydantic import BaseModel

    from server.contexts.workshop.domain.job import Job
    from server.kernel.scope import Label, Scope
    from server.kernel.storage.ports import Document, DocumentStore, Page, Storage

__all__ = ["CONSULTS", "CONSULT_LOCKS", "ConsultDocuments", "JobWrite"]

CONSULTS = "workshop.consult"
CONSULT_LOCKS = "workshop.consult_lock"
"""每个委托一份占位文档（id 是委托号，记最近一场会诊）：同一委托同时至多一场，靠它比较交换。"""
_PAGE = 200

JobWrite = tuple["Job", "Label", "int | None", "tuple[str, BaseModel] | None"]
"""一起写的一件派工：派工、标签、读到的版本（新建为 ``None``）、（可选的）事件。"""


class ConsultDocuments:
    """会诊集合的读写。"""

    async def get(self, store: DocumentStore, scope: Scope,
                  consult_id: str) -> tuple[Consult, Document] | None:
        """读一场会诊；没有（或是别的主人的）交回 ``None``。"""
        doc = await store.get(scope, CONSULTS, consult_id)
        return None if doc is None else (Consult.from_body(doc.id, doc.body), doc)

    async def lock(self, store: DocumentStore, scope: Scope,
                   commission_id: str) -> tuple[str, int] | None:
        """这件委托的占位：最近一场会诊的 id 与占位文档的版本；没有交回 ``None``。"""
        doc = await store.get(scope, CONSULT_LOCKS, commission_id)
        return None if doc is None else (str(doc.body["consult_id"]), doc.version)

    async def find(self, store: DocumentStore, scope: Scope, *,
                   where: dict[str, Any] | None = None) -> list[tuple[Consult, Document]]:
        """按条件列会诊，按 ``created_at`` 先后，翻完所有页。"""
        out: list[tuple[Consult, Document]] = []
        after: str | None = None
        while True:
            page: Page[Document] = await store.query(
                scope, CONSULTS, where=where, order_by="created_at", limit=_PAGE, after=after)
            out.extend((Consult.from_body(d.id, d.body), d) for d in page.items)
            if page.next_after is None:
                return out
            after = page.next_after

    async def write(self, storage: Storage, scope: Scope, consult: Consult, *, label: Label,
                    expected_version: int | None, jobs: Sequence[JobWrite] = (),
                    event: tuple[str, BaseModel] | None = None,
                    lock_version: int | None = None, lock: bool = False) -> Document:
        """一个事务里写会诊（比较交换）、它带出的派工与事件。

        会诊事件的信封带委托号；参与派工的事件信封不带（与 ``JobDocuments.write`` 同一规矩）。
        ``expected_version=None`` 只用于新建：已存在抛 ``VersionConflict``，绝不覆盖。
        ``lock`` 为真时同一事务按 ``lock_version`` 比较交换写这件委托的占位文档（新建为 ``None``）：
        两场并发开会诊只有一场写得进去。
        """
        async with storage.unit_of_work(scope) as uow:
            doc = await uow.documents.put(scope, CONSULTS, consult.id, consult.to_body(),
                                          label=label, expected_version=expected_version)
            for job, job_label, version, job_event in jobs:
                await uow.documents.put(scope, JOBS, job.id, job.to_body(), label=job_label,
                                        expected_version=version)
                if job_event is not None:
                    kind, payload = job_event
                    envelope = None if job.consult_role == "participant" else job.commission_id
                    uow.events.append(kind, payload.model_dump(mode="json"), label=job_label,
                                      commission_id=envelope)
            if lock and consult.commission_id is not None:
                await uow.documents.put(scope, CONSULT_LOCKS, consult.commission_id,
                                        {"consult_id": consult.id}, label=label,
                                        expected_version=lock_version)
            if event is not None:
                kind, payload = event
                uow.events.append(kind, payload.model_dump(mode="json"), label=label,
                                  commission_id=consult.commission_id)
        return doc
