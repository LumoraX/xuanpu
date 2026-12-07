"""文档集合 ``steward.inquiry``（契约稿第 12.4 节）：一件查证一份，id 是查证号。

正文是普通 JSON，时间存 UTC 的 ISO 串。标签：有发现（出自外面读来的页面）的查证标 ``external``，
其余标 ``owner``（问题、对象、搜索词出自主人的话或管家清洗过的词）。读出带文档版本，改写一律带版本
（比较交换）；新建用 ``expected_version=None``。由 W0b 的文档导出带走、注销时删。
"""

from __future__ import annotations

from dataclasses import dataclass
from datetime import UTC, datetime
from typing import TYPE_CHECKING, Any, cast

from server.contexts.steward.inquiry.domain.model import Finding, Inquiry, Source, WatchState
from server.kernel.scope import Label
from server.kernel.storage.ports import VersionConflict

if TYPE_CHECKING:
    from collections.abc import Callable, Sequence

    from server.kernel.events.envelope import EventAppender
    from server.kernel.scope import Scope
    from server.kernel.storage.ports import Document, DocumentStore, Storage

COLLECTION = "steward.inquiry"
_PAGE = 100
_RETRIES = 5


def iso(at: datetime | None) -> str | None:
    """时间 → UTC ISO 串；空为 None。"""
    return None if at is None else at.astimezone(UTC).isoformat()


def when(text: str | None) -> datetime | None:
    """ISO 串 → 时间；空为 None。"""
    return None if text is None else datetime.fromisoformat(text)


@dataclass(frozen=True)
class Versioned:
    """读出的查证与文档版本。"""

    value: Inquiry
    version: int


def label_of(scope: Scope, inq: Inquiry) -> Label:
    """这份文档的标签：有外来的发现就是 external，否则 owner（本隔间）。"""
    return Label(scope.compartment, "external" if inq.findings else "owner")


def _finding_body(f: Finding) -> dict[str, Any]:
    """一条发现 → 正文。"""
    s = f.source
    return {"text": f.text, "value_key": f.value_key, "assertion_id": f.assertion_id,
            "source": {"title": s.title, "url": s.url, "domain": s.domain,
                       "fetched_at": iso(s.fetched_at)}}


def _watch_body(w: WatchState | None) -> dict[str, Any] | None:
    """盯着的进度 → 正文。"""
    if w is None:
        return None
    return {"rule": w.rule, "threshold": w.threshold, "until": iso(w.until),
            "next_check_at": iso(w.next_check_at), "baseline_key": w.baseline_key,
            "last_key": w.last_key, "checks": w.checks, "changes": w.changes,
            "unavailable_streak": w.unavailable_streak}


def to_body(inq: Inquiry) -> dict[str, Any]:
    """查证 → 文档正文（``watch_kind`` 等平铺字段供查询用）。"""
    return {
        "kind": inq.kind, "urgency": inq.urgency, "trigger": inq.trigger,
        "question": inq.question, "subject": inq.subject, "aspect": inq.aspect,
        "terms": list(inq.terms), "state": inq.state, "opened_at": iso(inq.opened_at),
        "max_searches": inq.max_searches, "purpose": inq.purpose, "depth": inq.depth,
        "commission_id": inq.commission_id, "job_id": inq.job_id,
        "shelved_reason": inq.shelved_reason, "searches_used": inq.searches_used,
        "reads_used": inq.reads_used, "findings": [_finding_body(f) for f in inq.findings],
        "agreeing_sources": inq.agreeing_sources, "scrubbed": dict(inq.scrubbed),
        "watch": _watch_body(inq.watch), "source_message_id": inq.source_message_id,
        "source_text": inq.source_text, "source_people": list(inq.source_people),
        "resolved_at": iso(inq.resolved_at), "subject_kind": inq.subject_kind,
        "background": inq.background,
    }


def _finding(b: dict[str, Any]) -> Finding:
    """正文 → 一条发现。"""
    s = b["source"]
    return Finding(b["text"], b["value_key"], b["assertion_id"],
                   Source(s["title"], s["url"], s["domain"],
                          cast("datetime", when(s["fetched_at"]))))


def _watch(b: dict[str, Any] | None) -> WatchState | None:
    """正文 → 盯着的进度。"""
    if b is None:
        return None
    return WatchState(rule=b["rule"], threshold=b["threshold"],
                      until=cast("datetime", when(b["until"])),
                      next_check_at=when(b["next_check_at"]), baseline_key=b["baseline_key"],
                      last_key=b["last_key"], checks=int(b["checks"]),
                      changes=int(b["changes"]), unavailable_streak=int(b["unavailable_streak"]))


def from_doc(doc: Document) -> Versioned:
    """文档 → 查证（库里有坏数据就响，不补缺省值）。"""
    b = doc.body
    inq = Inquiry(
        id=doc.id, kind=b["kind"], urgency=b["urgency"], trigger=b["trigger"],
        question=b["question"], subject=b["subject"], aspect=b["aspect"],
        terms=tuple(b["terms"]), state=b["state"],
        opened_at=cast("datetime", when(b["opened_at"])), max_searches=int(b["max_searches"]),
        purpose=b["purpose"], depth=b["depth"], commission_id=b["commission_id"],
        job_id=b["job_id"], shelved_reason=b["shelved_reason"],
        searches_used=int(b["searches_used"]), reads_used=int(b["reads_used"]),
        findings=tuple(_finding(f) for f in b["findings"]),
        agreeing_sources=int(b["agreeing_sources"]),
        scrubbed=tuple(sorted((str(k), int(v)) for k, v in b["scrubbed"].items())),
        watch=_watch(b["watch"]), source_message_id=b["source_message_id"],
        source_text=b["source_text"], source_people=tuple(b["source_people"]),
        resolved_at=when(b["resolved_at"]),
        subject_kind=b.get("subject_kind", ""),
        background=bool(b.get("background", False)))
    return Versioned(inq, doc.version)


async def load(docs: DocumentStore, scope: Scope, inquiry_id: str) -> Versioned | None:
    """读一件；没有（或属于别的主人）为 None。"""
    doc = await docs.get(scope, COLLECTION, inquiry_id)
    return None if doc is None else from_doc(doc)


async def save(docs: DocumentStore, scope: Scope, inq: Inquiry, *, version: int | None) -> int:
    """写一件（``version`` 为 None 是新建），交回新版本。"""
    doc = await docs.put(scope, COLLECTION, inq.id, to_body(inq), label=label_of(scope, inq),
                         expected_version=version)
    return doc.version


async def query(docs: DocumentStore, scope: Scope,
                where: dict[str, Any] | None = None) -> list[Inquiry]:
    """翻完符合条件的查证，最新开的在前。"""
    out: list[Inquiry] = []
    after: str | None = None
    while True:
        page = await docs.query(scope, COLLECTION, where=where, limit=_PAGE, after=after)
        out.extend(from_doc(d).value for d in page.items)
        if page.next_after is None:
            break
        after = page.next_after
    return sorted(out, key=lambda i: (i.opened_at, i.id), reverse=True)


type Events = Callable[[Inquiry], Sequence[tuple[str, dict[str, Any]]]]
"""改后的查证 → 同一事务里要发的事件（类型，载荷）。"""


async def _update_once(storage: Storage, scope: Scope, inquiry_id: str,
                       change: Callable[[Inquiry], Inquiry | None],
                       events: Events | None) -> Inquiry | None:
    """一次读改写（冲突时整个事务作废、``VersionConflict`` 往外抛）。"""
    async with storage.unit_of_work(scope) as uow:
        found = await load(uow.documents, scope, inquiry_id)
        if found is None:
            return None
        updated = change(found.value)
        if updated is None:
            return None
        await save(uow.documents, scope, updated, version=found.version)
        append(uow.events, scope, events(updated) if events else ())
    return updated


def append(appender: EventAppender, scope: Scope,
           events: Sequence[tuple[str, dict[str, Any]]]) -> None:
    """追加本线事件；载荷只有引用与计数，标签取主人的（本隔间）。"""
    for kind, payload in events:
        appender.append(kind, payload, label=Label(scope.compartment, "owner"))


async def update(storage: Storage, scope: Scope, inquiry_id: str,
                 change: Callable[[Inquiry], Inquiry | None], *,
                 events: Events | None = None) -> Inquiry | None:
    """读、改、按版本写回；``change`` 交回 None 表示不改。冲突就重读再改。

    Raises:
        VersionConflict: 争用过多（重试 5 次仍冲突）。
    """
    for _ in range(_RETRIES):
        try:
            return await _update_once(storage, scope, inquiry_id, change, events)
        except VersionConflict:
            continue
    raise VersionConflict(f"查证 {inquiry_id} 争用过多")


async def create(storage: Storage, scope: Scope, inq: Inquiry,
                 events: Sequence[tuple[str, dict[str, Any]]] = ()) -> None:
    """新建一件并在同一事务里发事件。"""
    async with storage.unit_of_work(scope) as uow:
        await save(uow.documents, scope, inq, version=None)
        append(uow.events, scope, events)


__all__ = ["COLLECTION", "Events", "Versioned", "append", "create", "from_doc", "iso",
           "label_of", "load", "query", "save", "to_body", "update", "when"]
