"""久不回的两个文档集合（契约稿第 12.4 节）：``governance.silence_settings``、``governance.silence_watch``。

正文是普通 JSON，时间存 UTC 的 ISO 串（按字串比较即按时间比较）；标签一律 ``trust="owner"``——
盯守里的摘要来自判定（闸门查过不含外部原文），设置是主人自己的。读出带文档版本，改写一律带版本
（比较交换）；新建用 ``expected_version=None``，已存在抛 ``VersionConflict``。
"""

from __future__ import annotations

from dataclasses import dataclass
from datetime import UTC, datetime
from typing import TYPE_CHECKING, Any, cast

from server.contexts.governance.silence.domain.due import DueVerdict
from server.contexts.governance.silence.domain.settings import SilenceSettings
from server.contexts.governance.silence.domain.watch import SilenceWatch
from server.kernel.scope import OWNER_LABEL
from server.kernel.storage.ports import VersionConflict

if TYPE_CHECKING:
    from collections.abc import Callable

    from server.kernel.scope import Scope
    from server.kernel.storage.ports import Document, DocumentStore, Storage

SETTINGS = "governance.silence_settings"
"""设置集合：每位主人一份，id 是 ``SETTINGS_ID``。"""
SETTINGS_ID = "settings"
WATCHES = "governance.silence_watch"
"""盯守集合：每件等主人定的事一份，id 是判定号。"""
_PAGE = 100


def iso(at: datetime | None) -> str | None:
    """时间 → UTC ISO 串；空为 None。"""
    return None if at is None else at.astimezone(UTC).isoformat()


def _when(text: str | None) -> datetime | None:
    """ISO 串 → 时间；空为 None。"""
    return None if text is None else datetime.fromisoformat(text)


@dataclass(frozen=True)
class Versioned[T]:
    """读出的值与文档版本。"""

    value: T
    version: int


# ---- 设置 ----


async def load_settings(docs: DocumentStore, scope: Scope) -> Versioned[SilenceSettings] | None:
    """读这位主人的设置；从没改过为 None（调用方用缺省值）。"""
    doc = await docs.get(scope, SETTINGS, SETTINGS_ID)
    if doc is None:
        return None
    b = doc.body
    settings = SilenceSettings(enabled=bool(b["enabled"]), hours=int(b["hours"]),
                               updated_at=_when(b["updated_at"]))
    return Versioned(settings, doc.version)


async def settings_or_default(docs: DocumentStore, scope: Scope,
                              default_hours: int) -> SilenceSettings:
    """读设置；从没改过交回缺省（开着、``default_hours`` 小时、没改过）。"""
    found = await load_settings(docs, scope)
    return SilenceSettings(hours=default_hours) if found is None else found.value


async def save_settings(docs: DocumentStore, scope: Scope, settings: SilenceSettings, *,
                        version: int | None) -> None:
    """写设置（``version`` 为 None 是第一次写）。"""
    await docs.put(scope, SETTINGS, SETTINGS_ID,
                   {"enabled": settings.enabled, "hours": settings.hours,
                    "updated_at": iso(settings.updated_at)},
                   label=OWNER_LABEL, expected_version=version)


# ---- 盯守 ----


def _verdict_body(v: DueVerdict | None) -> dict[str, Any] | None:
    """结论 → 正文。"""
    return None if v is None else {"kind": v.kind, "rule": v.rule, "reason": v.reason}


def to_body(w: SilenceWatch) -> dict[str, Any]:
    """盯守 → 文档正文。"""
    return {
        "action": w.action, "summary": w.summary, "effect": w.effect,
        "on_silence": w.on_silence, "wait_until": iso(w.wait_until),
        "remind_at": iso(w.remind_at), "deadline": iso(w.deadline), "draft_ref": w.draft_ref,
        "commission_id": w.commission_id, "state": w.state, "held_reason": w.held_reason,
        "verdict": _verdict_body(w.verdict), "owner_edits": w.owner_edits,
        "butler_edited": w.butler_edited, "notified_at": iso(w.notified_at),
        "reminded_at": iso(w.reminded_at), "reported_at": iso(w.reported_at),
        "close_reason": w.close_reason, "created_at": iso(w.created_at),
        "updated_at": iso(w.updated_at),
    }


def from_doc(doc: Document) -> Versioned[SilenceWatch]:
    """文档 → 盯守（构造时的校验照常跑：库里有坏数据就响）。"""
    b = doc.body
    raw = b["verdict"]
    verdict = None if raw is None else DueVerdict(raw["kind"], raw["rule"], raw["reason"])
    watch = SilenceWatch(
        decision_id=doc.id, action=b["action"], summary=b["summary"], effect=b["effect"],
        on_silence=b["on_silence"], wait_until=_when(b["wait_until"]),
        remind_at=_when(b["remind_at"]), deadline=_when(b["deadline"]),
        draft_ref=b["draft_ref"], commission_id=b["commission_id"], state=b["state"],
        created_at=cast("datetime", _when(b["created_at"])),
        updated_at=cast("datetime", _when(b["updated_at"])), held_reason=b["held_reason"],
        verdict=verdict, owner_edits=int(b["owner_edits"]),
        butler_edited=bool(b["butler_edited"]), notified_at=_when(b["notified_at"]),
        reminded_at=_when(b["reminded_at"]), reported_at=_when(b["reported_at"]),
        close_reason=b["close_reason"])
    return Versioned(watch, doc.version)


async def load_watch(docs: DocumentStore, scope: Scope,
                     decision_id: str) -> Versioned[SilenceWatch] | None:
    """读一份盯守；没有（或属于别的主人）为 None。"""
    doc = await docs.get(scope, WATCHES, decision_id)
    return None if doc is None else from_doc(doc)


async def save_watch(docs: DocumentStore, scope: Scope, watch: SilenceWatch, *,
                     version: int | None) -> int:
    """写一份盯守（``version`` 为 None 是新建），交回新版本。"""
    doc = await docs.put(scope, WATCHES, watch.decision_id, to_body(watch), label=OWNER_LABEL,
                         expected_version=version)
    return doc.version


async def query_watches(docs: DocumentStore, scope: Scope,
                        where: dict[str, Any] | None = None) -> list[Versioned[SilenceWatch]]:
    """翻完符合条件的盯守，最早建的在前。"""
    out: list[Versioned[SilenceWatch]] = []
    after: str | None = None
    while True:
        page = await docs.query(scope, WATCHES, where=where, limit=_PAGE, after=after)
        out.extend(from_doc(d) for d in page.items)
        if page.next_after is None:
            break
        after = page.next_after
    return sorted(out, key=lambda v: (v.value.created_at, v.value.decision_id))


async def delete_watch(docs: DocumentStore, scope: Scope, decision_id: str,
                       version: int) -> None:
    """真删一份盯守（清扫用）。"""
    await docs.delete(scope, WATCHES, decision_id, expected_version=version)


__all__ = ["SETTINGS", "SETTINGS_ID", "WATCHES", "Versioned", "delete_watch", "from_doc", "iso",
           "load_settings", "load_watch", "query_watches", "save_settings", "save_watch",
           "settings_or_default", "to_body", "update_watch"]


# ---- 比较交换地改一份盯守 ----

_RETRIES = 5


async def _update_once(storage: Storage, scope: Scope, decision_id: str,
                       change: Callable[[SilenceWatch], SilenceWatch | None],
                       event: tuple[str, Callable[[SilenceWatch], dict[str, Any]]] | None
                       ) -> SilenceWatch | None:
    """一次读改写（冲突时整个事务作废、``VersionConflict`` 往外抛）。"""
    async with storage.unit_of_work(scope) as uow:
        found = await load_watch(uow.documents, scope, decision_id)
        if found is None:
            return None
        updated = change(found.value)
        if updated is None:
            return None
        await save_watch(uow.documents, scope, updated, version=found.version)
        if event is not None:
            uow.events.append(event[0], event[1](updated), label=OWNER_LABEL)
    return updated


async def update_watch(storage: Storage, scope: Scope, decision_id: str,
                       change: Callable[[SilenceWatch], SilenceWatch | None], *,
                       event: tuple[str, Callable[[SilenceWatch], dict[str, Any]]] | None = None
                       ) -> SilenceWatch | None:
    """读、改、按版本写回；``change`` 交回 None 表示不改（交回 None）。冲突就重读再改。

    ``event`` 给了时，在同一事务里追加这条事件（载荷由改后的盯守算）。交回写回的盯守。

    Raises:
        VersionConflict: 争用过多（重试 5 次仍冲突），留给事件框架重投。
    """
    for _ in range(_RETRIES):
        try:
            return await _update_once(storage, scope, decision_id, change, event)
        except VersionConflict:
            continue
    raise VersionConflict(f"盯守 {decision_id} 争用过多，留待重投")
