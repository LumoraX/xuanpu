"""纠偏学习（E2）的文档存储适配器。

独占 W4-0 契约稿第 10.3 节分配的三个按主人隔离文档集合（零新 SQL 迁移，自动随
``DocumentExportable`` 导出并在注销时彻底删除）：

- ``steward.correction_log``：口头纠偏学到的偏好与纠错日志；
- ``steward.anonymous_counts``：不含任何文本与实体 id 的纯整数改进计数；
- ``steward.repeat_pattern``：重复委托结构指纹、滑动窗口样本与 90 天静默期记录。
"""

from __future__ import annotations

from dataclasses import dataclass
from datetime import UTC, datetime
from typing import TYPE_CHECKING, Any

from server.contexts.steward.learning.domain.counters import (
    AnonymousCounts,
    CounterBucket,
    increment_bucket,
)
from server.contexts.steward.learning.domain.patterns import PatternRecord
from server.kernel.scope import OWNER_LABEL
from server.kernel.storage.ports import Document, VersionConflict

if TYPE_CHECKING:
    from collections.abc import Callable, Mapping, Sequence

    from server.contexts.steward.learning.events import (
        CorrectionKind,
        CorrectionLearned,
        PatternSpotted,
    )
    from server.kernel.scope import Label, Scope
    from server.kernel.storage.ports import Storage

CORRECTION_LOG = "steward.correction_log"
"""纠偏日志集合名。"""
ANONYMOUS_COUNTS = "steward.anonymous_counts"
"""本机匿名计数集合名（单例文档 id 为 ``current``）。"""
REPEAT_PATTERN = "steward.repeat_pattern"
"""重复委托模式集合名。"""

_COUNTS_ID = "current"
_RETRIES = 5
_PAGE = 200


@dataclass(frozen=True)
class CorrectionEntry:
    """``steward.correction_log`` 中的一条纠偏记录。"""

    correction_id: str
    kind: CorrectionKind
    assertion_id: str | None
    predicate: str | None
    value: str | None
    summary: str
    replace_kind: str | None
    replace_id: str | None
    persisted_preference: bool
    recorded_at: datetime
    forgotten: bool = False


def _utc_iso(value: datetime | None) -> str | None:
    """时间转为 UTC ISO 字符串；``None`` 原样返回。"""
    return None if value is None else value.astimezone(UTC).isoformat()


def _parse_dt(value: Any) -> datetime | None:
    """从 ISO 字符串还原时间；``None`` 原样返回。"""
    return None if value is None else datetime.fromisoformat(str(value))


def _correction_body(entry: CorrectionEntry) -> dict[str, Any]:
    """纠偏记录序列化为文档正文。"""
    return {
        "correction_id": entry.correction_id,
        "kind": entry.kind,
        "assertion_id": entry.assertion_id,
        "predicate": entry.predicate,
        "value": entry.value,
        "summary": entry.summary,
        "replace_kind": entry.replace_kind,
        "replace_id": entry.replace_id,
        "persisted_preference": entry.persisted_preference,
        "recorded_at": _utc_iso(entry.recorded_at),
        "forgotten": entry.forgotten,
    }


def _correction_from(doc: Document) -> CorrectionEntry:
    """从文档还原纠偏记录。"""
    b = doc.body
    return CorrectionEntry(
        correction_id=str(b["correction_id"]),
        kind=b["kind"],
        assertion_id=b.get("assertion_id"),
        predicate=b.get("predicate"),
        value=b.get("value"),
        summary=str(b["summary"]),
        replace_kind=b.get("replace_kind"),
        replace_id=b.get("replace_id"),
        persisted_preference=bool(b["persisted_preference"]),
        recorded_at=datetime.fromisoformat(str(b["recorded_at"])),
        forgotten=bool(b.get("forgotten", False)),
    )


def _pattern_body(record: PatternRecord, *, proposed_history: Sequence[datetime]) -> dict[str, Any]:
    """重复模式记录序列化为文档正文。"""
    return {
        "pattern_id": record.pattern_id,
        "fingerprint": record.fingerprint,
        "summary": record.summary,
        "capability_kind": record.capability_kind,
        "input_extensions": list(record.input_extensions),
        "action_sequence": list(record.action_sequence),
        "output_format": record.output_format,
        "occurrences": [_utc_iso(at) for at in record.occurrences],
        "muted_until": _utc_iso(record.muted_until),
        "last_proposed_at": _utc_iso(record.last_proposed_at),
        "last_proposal_id": record.last_proposal_id,
        "last_spotted_count": record.last_spotted_count,
        "draft_failures": record.draft_failures,
        "proposed_history": [_utc_iso(at) for at in proposed_history],
    }


def _pattern_from(doc: Document) -> tuple[PatternRecord, tuple[datetime, ...]]:
    """从文档还原重复模式记录及历史提议时间戳。"""
    b = doc.body
    occurrences = tuple(datetime.fromisoformat(str(raw)) for raw in b.get("occurrences", ()))
    history = tuple(datetime.fromisoformat(str(raw)) for raw in b.get("proposed_history", ()))
    record = PatternRecord(
        pattern_id=str(b["pattern_id"]),
        fingerprint=str(b["fingerprint"]),
        summary=str(b["summary"]),
        capability_kind=b["capability_kind"],
        input_extensions=tuple(str(x) for x in b.get("input_extensions", ())),
        action_sequence=tuple(str(x) for x in b.get("action_sequence", ())),
        output_format=str(b.get("output_format", "")),
        occurrences=occurrences,
        muted_until=_parse_dt(b.get("muted_until")),
        last_proposed_at=_parse_dt(b.get("last_proposed_at")),
        last_proposal_id=b.get("last_proposal_id"),
        last_spotted_count=int(b.get("last_spotted_count", 0)),
        draft_failures=int(b.get("draft_failures", 0)),
    )
    return record, history


class LearningDocuments:
    """纠偏学习三个文档集合的按主人隔离读写适配器。"""

    def __init__(self, storage: Callable[[], Storage]) -> None:
        """延迟注入核心存储端口。"""
        self._storage = storage

    async def _list_all(
        self,
        scope: Scope,
        collection: str,
        *,
        where: Mapping[str, Any] | None = None,
        order_by: str | None = None,
    ) -> list[Document]:
        """翻页取出本主人指定集合中的全部匹配文档。"""
        docs: list[Document] = []
        after: str | None = None
        while True:
            page = await self._storage().documents.query(
                scope, collection, where=where, order_by=order_by, limit=_PAGE, after=after,
            )
            docs.extend(page.items)
            if page.next_after is None:
                return docs
            after = page.next_after

    # ---- 纠偏日志 ----

    async def save_correction(
        self,
        scope: Scope,
        entry: CorrectionEntry,
        *,
        event: CorrectionLearned | None = None,
        label: Label = OWNER_LABEL,
    ) -> CorrectionEntry:
        """写入或更新一条纠偏日志；如提供 ``CorrectionLearned`` 事件则在同事务追加。"""
        body = _correction_body(entry)
        for _ in range(_RETRIES):
            try:
                async with self._storage().unit_of_work(scope) as uow:
                    old = await uow.documents.get(scope, CORRECTION_LOG, entry.correction_id)
                    await uow.documents.put(
                        scope, CORRECTION_LOG, entry.correction_id, body,
                        label=label, expected_version=None if old is None else old.version,
                    )
                    if event is not None:
                        uow.events.append("steward.CorrectionLearned", event.model_dump(), label=label)
                return entry
            except VersionConflict:
                continue
        raise VersionConflict(f"{CORRECTION_LOG}/{entry.correction_id} 改写冲突重试耗尽")

    async def get_correction(self, scope: Scope, correction_id: str) -> CorrectionEntry | None:
        """按 id 读取一条纠偏日志。"""
        doc = await self._storage().documents.get(scope, CORRECTION_LOG, correction_id)
        return None if doc is None else _correction_from(doc)

    async def list_corrections(
        self, scope: Scope, *, include_forgotten: bool = False,
    ) -> list[CorrectionEntry]:
        """列出本主人的纠偏记录，按记录时间倒序。"""
        where = None if include_forgotten else {"forgotten": False}
        docs = await self._list_all(scope, CORRECTION_LOG, where=where, order_by="-recorded_at")
        return [_correction_from(doc) for doc in docs]

    # ---- 匿名计数 ----

    async def get_counts(self, scope: Scope) -> AnonymousCounts:
        """读取本主人的匿名改进计数；未初始化时返回全 0 快照。"""
        doc = await self._storage().documents.get(scope, ANONYMOUS_COUNTS, _COUNTS_ID)
        if doc is None:
            return AnonymousCounts()
        return AnonymousCounts.from_body(doc.body)

    async def increment_count(
        self, scope: Scope, bucket: CounterBucket, *, now: datetime, delta: int = 1,
    ) -> AnonymousCounts:
        """原子累加本主人匿名计数的一个纯整数桶（写前强制过零内容守卫）。"""
        for _ in range(_RETRIES):
            try:
                async with self._storage().unit_of_work(scope) as uow:
                    old = await uow.documents.get(scope, ANONYMOUS_COUNTS, _COUNTS_ID)
                    current = AnonymousCounts() if old is None else AnonymousCounts.from_body(old.body)
                    updated = increment_bucket(current, bucket, now=now, delta=delta)
                    await uow.documents.put(
                        scope, ANONYMOUS_COUNTS, _COUNTS_ID, updated.to_body(),
                        label=OWNER_LABEL, expected_version=None if old is None else old.version,
                    )
                return updated
            except VersionConflict:
                continue
        raise VersionConflict(f"{ANONYMOUS_COUNTS}/{_COUNTS_ID} 累加冲突重试耗尽")

    # ---- 重复模式 ----

    async def get_pattern(
        self, scope: Scope, pattern_id: str,
    ) -> tuple[PatternRecord, tuple[datetime, ...]] | None:
        """按模式 id 读取重复模式记录与历史提议时间戳。"""
        doc = await self._storage().documents.get(scope, REPEAT_PATTERN, pattern_id)
        return None if doc is None else _pattern_from(doc)

    async def save_pattern(
        self,
        scope: Scope,
        record: PatternRecord,
        *,
        proposed_history: Sequence[datetime],
        event: PatternSpotted | None = None,
    ) -> PatternRecord:
        """保存重复模式记录；如提供 ``PatternSpotted`` 事件则在同事务追加。"""
        body = _pattern_body(record, proposed_history=proposed_history)
        for _ in range(_RETRIES):
            try:
                async with self._storage().unit_of_work(scope) as uow:
                    old = await uow.documents.get(scope, REPEAT_PATTERN, record.pattern_id)
                    await uow.documents.put(
                        scope, REPEAT_PATTERN, record.pattern_id, body,
                        label=OWNER_LABEL, expected_version=None if old is None else old.version,
                    )
                    if event is not None:
                        uow.events.append("steward.PatternSpotted", event.model_dump(), label=OWNER_LABEL)
                return record
            except VersionConflict:
                continue
        raise VersionConflict(f"{REPEAT_PATTERN}/{record.pattern_id} 保存冲突重试耗尽")

    async def list_patterns(
        self, scope: Scope,
    ) -> list[tuple[PatternRecord, tuple[datetime, ...]]]:
        """列出本主人的全部重复模式记录。"""
        docs = await self._list_all(scope, REPEAT_PATTERN)
        return [_pattern_from(doc) for doc in docs]

    async def find_pattern_by_proposal(
        self, scope: Scope, proposal_id: str,
    ) -> tuple[PatternRecord, tuple[datetime, ...]] | None:
        """根据提议 id 反查对应的重复模式记录（供拒绝后写入 90 天静默期）。"""
        docs = await self._list_all(
            scope, REPEAT_PATTERN, where={"last_proposal_id": proposal_id},
        )
        if not docs:
            return None
        return _pattern_from(docs[0])

    async def recent_proposed_timestamps(self, scope: Scope) -> list[datetime]:
        """收集本主人所有模式的历史提议时间戳（用于计算每周提议上限）。"""
        all_times: list[datetime] = []
        for _, history in await self.list_patterns(scope):
            all_times.extend(history)
        return all_times


__all__ = [
    "ANONYMOUS_COUNTS",
    "CORRECTION_LOG",
    "REPEAT_PATTERN",
    "CorrectionEntry",
    "LearningDocuments",
]
