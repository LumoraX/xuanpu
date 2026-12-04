"""派工文档（集合 ``workshop.job``）的读写：写只经调用方给的事务，事件同事务登记。"""

from __future__ import annotations

from typing import TYPE_CHECKING, Any

from server.contexts.workshop.api import JobId
from server.contexts.workshop.domain.job import Job

if TYPE_CHECKING:
    from pydantic import BaseModel

    from server.contexts.workshop.api import JobState
    from server.kernel.scope import Label, Scope
    from server.kernel.storage.ports import Document, DocumentStore, Page, Storage

__all__ = ["JOBS", "JobDocuments", "StoredJob"]

JOBS = "workshop.job"
_PAGE = 200

StoredJob = tuple[Job, "Document"]
"""派工与它存着的文档（版本号、标签）。"""


class JobDocuments:
    """派工集合的读写。"""

    async def get(self, store: DocumentStore, scope: Scope, job_id: str) -> StoredJob | None:
        """读一件派工；没有（或是别的主人的）返回 ``None``。"""
        doc = await store.get(scope, JOBS, job_id)
        return None if doc is None else (Job.from_body(JobId(doc.id), doc.body), doc)

    async def find(self, store: DocumentStore, scope: Scope, *,
                   where: dict[str, Any] | None = None) -> list[StoredJob]:
        """按条件列派工，按 ``created_at`` 先后，翻完所有页。"""
        out: list[StoredJob] = []
        after: str | None = None
        while True:
            page: Page[Document] = await store.query(
                scope, JOBS, where=where, order_by="created_at", limit=_PAGE, after=after)
            out.extend((Job.from_body(JobId(d.id), d.body), d) for d in page.items)
            if page.next_after is None:
                return out
            after = page.next_after

    async def in_states(self, store: DocumentStore, scope: Scope,
                        states: tuple[JobState, ...]) -> list[StoredJob]:
        """列处在这些状态里的派工。"""
        return await self.find(store, scope, where={"state": {"$in": list(states)}})

    async def write(self, storage: Storage, scope: Scope, job: Job, *, label: Label,
                    expected_version: int | None,
                    event: tuple[str, BaseModel] | None = None) -> Document:
        """一个事务里写派工并登记事件（执行者取 ``scope``，委托号走信封）。

        会诊的参与派工信封不带委托号（N7 设计稿第 5.6 节）：L8 只看信封认回报，参与者单个交付不能
        被当成委托办完了；用量看 ``RunRequest.commission_id``，照样算在委托上。

        ``expected_version=None`` 只用于新建：已存在抛 ``VersionConflict``，绝不覆盖。
        """
        async with storage.unit_of_work(scope) as uow:
            doc = await uow.documents.put(scope, JOBS, job.id, job.to_body(), label=label,
                                          expected_version=expected_version)
            if event is not None:
                kind, payload = event
                commission = None if job.consult_role == "participant" else job.commission_id
                uow.events.append(kind, payload.model_dump(mode="json"), label=label,
                                  commission_id=commission)
        return doc
