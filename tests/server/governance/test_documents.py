"""治理文档读写与事件模型的测试（内存存储）。"""

from __future__ import annotations

from datetime import UTC, datetime, timedelta, timezone
from typing import Any

import pytest
from pydantic import ValidationError

from server.contexts.governance import events
from server.contexts.governance.adapters.documents import (
    GovernanceDocuments,
    label_for,
    stamp,
)
from server.contexts.governance.domain.models import Decision, RecordItem, UndoEntry
from server.kernel.gate.ports import Origin
from server.kernel.scope import OWNER_LABEL, Actor
from server.kernel.storage.memory import MemoryStorage
from server.kernel.storage.ports import VersionConflict
from tests.fakes.scope import scope_for

T0 = datetime(2026, 11, 30, 8, 0, tzinfo=UTC)
DOCS = GovernanceDocuments()


def _decision(id: str, *, at: datetime = T0, **kw: Any) -> Decision:
    """造一条判定。"""
    base: dict[str, Any] = {
        "id": id, "effect": "owner_domain", "action": "note.create", "target": None,
        "origin": Origin.OWNER_SAID, "tainted": False, "summary": "记了一条",
        "verdict": "allow", "rule": "R3", "reason": "", "created_at": at}
    base.update(kw)
    return Decision(**base)


def _record(id: str, at: datetime) -> RecordItem:
    """造一行留痕。"""
    return RecordItem(id=id, at=at, actor=Actor("butler", "butler"), kind="decided",
                      action="note.create", summary="记了一条")


async def _put(store: MemoryStorage, scope: Any, d: Decision) -> None:
    """写一条判定。"""
    async with store.unit_of_work(scope) as uow:
        await DOCS.put_decision(uow, scope, d, expected_version=None)


async def test_decision_roundtrip_including_foreign_effect() -> None:
    """判定存取往返相等，EffectClass 之外的 effect 也能原样读回。"""
    store, scope = MemoryStorage(), scope_for()
    d = _decision("dec_1", effect="teleport", target="self", outcome="unknown",
                  waiting="unknown_outcome", wait_until=T0 + timedelta(hours=1),
                  idempotency_key="k", resolved_at=T0)
    await _put(store, scope, d)
    got = await DOCS.decision(store.documents, scope, "dec_1")
    assert got == (d, 1)
    assert await DOCS.decision(store.documents, scope, "nope") is None


async def test_undo_roundtrip_and_delete() -> None:
    """撤回句柄存取、改写、删除。"""
    store, scope = MemoryStorage(), scope_for()
    e = UndoEntry(id="und_1", command="note.restore", inverse={"id": "n1"},
                  summary="恢复", status="available", created_at=T0,
                  expires_at=T0 + timedelta(days=30))
    async with store.unit_of_work(scope) as uow:
        await DOCS.put_undo(uow, scope, e, expected_version=None)
    assert await DOCS.undo(store.documents, scope, "und_1") == (e, 1)
    assert await DOCS.expired_undos(store.documents, scope, T0) == []
    assert [x.id for x, _ in await DOCS.expired_undos(
        store.documents, scope, T0 + timedelta(days=31))] == ["und_1"]
    async with store.unit_of_work(scope) as uow:
        await DOCS.delete_undo(uow, scope, "und_1", version=1)
    assert await DOCS.undo(store.documents, scope, "und_1") is None


async def test_has_unknown_filters() -> None:
    """has_unknown 只认同主人、同 key、结果不明且未拍板的。"""
    store, a, b = MemoryStorage(), scope_for("own_a"), scope_for("own_b")
    unknown: dict[str, Any] = {"waiting": "unknown_outcome", "outcome": "unknown", "idempotency_key": "k"}
    await _put(store, a, _decision("dec_1", **unknown))
    await _put(store, a, _decision("dec_2", **{**unknown, "idempotency_key": "other"}))
    assert await DOCS.has_unknown(store.documents, a, "k")
    assert not await DOCS.has_unknown(store.documents, a, "none")
    assert not await DOCS.has_unknown(store.documents, b, "k")
    await _put(store, a, _decision("dec_3", **{**unknown, "idempotency_key": "r",
                                               "resolution": "approved"}))
    await _put(store, a, _decision("dec_4", idempotency_key="c", waiting="confirm"))
    assert not await DOCS.has_unknown(store.documents, a, "r")
    assert not await DOCS.has_unknown(store.documents, a, "c")


async def test_waiting_ordered_and_unresolved_only() -> None:
    """waiting 按 created_at 升序，只含未拍板且在等的。"""
    store, scope = MemoryStorage(), scope_for()
    await _put(store, scope, _decision("dec_late", at=T0 + timedelta(hours=2), waiting="confirm"))
    await _put(store, scope, _decision("dec_early", at=T0, waiting="unknown_outcome"))
    await _put(store, scope, _decision("dec_done", waiting="confirm", resolution="rejected"))
    await _put(store, scope, _decision("dec_plain"))
    got = await DOCS.waiting(store.documents, scope)
    assert [d.id for d in got] == ["dec_early", "dec_late"]
    assert all(d.is_waiting for d in got)


async def test_waiting_follows_pages() -> None:
    """翻完所有页：超过一页也不漏。"""
    store, scope = MemoryStorage(), scope_for()
    async with store.unit_of_work(scope) as uow:
        for i in range(450):
            await DOCS.put_decision(
                uow, scope, _decision(f"dec_{i:03d}", at=T0 + timedelta(seconds=i),
                                      waiting="confirm"), expected_version=None)
    assert len(await DOCS.waiting(store.documents, scope)) == 450
    old = await DOCS.old_decisions(store.documents, scope, T0 + timedelta(seconds=300))
    assert len(old) == 300


def test_decision_flags() -> None:
    """is_waiting / is_settled 的各种组合。"""
    assert _decision("d", waiting="confirm", verdict="confirm").is_waiting
    assert not _decision("d", waiting="confirm", resolution="approved").is_waiting
    assert _decision("d", verdict="deny").is_settled
    assert _decision("d", outcome="done").is_settled
    assert not _decision("d").is_settled
    assert not _decision("d", outcome="unknown", waiting="unknown_outcome").is_settled
    assert _decision("d", outcome="unknown", waiting="unknown_outcome",
                     resolution="rejected").is_settled


async def test_append_record_only_creates() -> None:
    """同 id 第二次追加抛 VersionConflict。"""
    store, scope = MemoryStorage(), scope_for()
    async with store.unit_of_work(scope) as uow:
        await DOCS.append_record(uow, scope, _record("rec_1", T0))
    assert await DOCS.record(store.documents, scope, "rec_1") == _record("rec_1", T0)
    assert await DOCS.record(store.documents, scope, "rec_x") is None
    with pytest.raises(VersionConflict):
        async with store.unit_of_work(scope) as uow:
            await DOCS.append_record(uow, scope, _record("rec_1", T0))


async def test_records_page_descending_with_cursor() -> None:
    """三条（两条同一时刻）按 (at, id) 倒序，after_sort_key 翻页。"""
    store, scope = MemoryStorage(), scope_for()
    async with store.unit_of_work(scope) as uow:
        for rid, at in [("rec_a", T0), ("rec_b", T0), ("rec_c", T0 + timedelta(seconds=1))]:
            await DOCS.append_record(uow, scope, _record(rid, at))
    first = await DOCS.records_page(store.documents, scope, after_sort_key=None, limit=2)
    assert [r.id for r in first] == ["rec_c", "rec_b"]
    last_key = f"{stamp(first[-1].at)}|{first[-1].id}"
    rest = await DOCS.records_page(store.documents, scope, after_sort_key=last_key, limit=2)
    assert [r.id for r in rest] == ["rec_a"]


async def test_owner_isolation() -> None:
    """主人 B 读不到 A 的任何一种文档。"""
    store, a, b = MemoryStorage(), scope_for("own_a"), scope_for("own_b")
    await _put(store, a, _decision("dec_1", waiting="confirm"))
    async with store.unit_of_work(a) as uow:
        await DOCS.put_undo(uow, a, UndoEntry(
            id="und_1", command="c", inverse={}, summary="s", status="available",
            created_at=T0, expires_at=T0), expected_version=None)
        await DOCS.append_record(uow, a, _record("rec_1", T0))
    s = store.documents
    assert await DOCS.decision(s, b, "dec_1") is None
    assert await DOCS.undo(s, b, "und_1") is None
    assert await DOCS.record(s, b, "rec_1") is None
    assert await DOCS.waiting(s, b) == []
    assert await DOCS.records_page(s, b, after_sort_key=None, limit=10) == []
    assert await DOCS.expired_undos(s, b, T0 + timedelta(days=99)) == []
    assert await DOCS.old_decisions(s, b, T0 + timedelta(days=99)) == []


def test_stamp_requires_timezone_and_sorts() -> None:
    """stamp 要求带时区、换成 UTC、字典序即时间序。"""
    with pytest.raises(ValueError):
        stamp(datetime(2026, 1, 1))
    plus8 = timezone(timedelta(hours=8))
    assert stamp(datetime(2026, 1, 1, 8, tzinfo=plus8)) == "2026-01-01T00:00:00.000000+00:00"
    assert stamp(T0) < stamp(T0 + timedelta(microseconds=1))


def test_label_for_is_owner_label() -> None:
    """治理文档的标签是本隔间、主人自己的。"""
    assert label_for(scope_for()) == OWNER_LABEL


def test_event_models_forbid_extra() -> None:
    """事件模型多给字段抛 ValidationError。"""
    ok = events.GateDecided(decision_id="d", effect="e", action="a", target=None,
                            verdict="allow", rule="R3", summary="s", tainted=False)
    assert ok.rule == "R3"
    with pytest.raises(ValidationError):
        events.EffectRecorded(decision_id="d", outcome="done", receipt_ref=None,
                              extra=1)  # type: ignore[call-arg]
    with pytest.raises(ValidationError):
        events.DecisionRequested(decision_id="d", kind="bogus", summary="s")  # type: ignore[arg-type]
    events.UndoRegistered(undo_id="u", command="c", summary="s", expires_at=T0)
    events.UndoPerformed(undo_id="u", ok=True, reason=None)
    events.DecisionMade(decision_id="d", resolution="approved")
    events.Forgotten(context="memory", kind="fact", cause_event_id="evt_1")
