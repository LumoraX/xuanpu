"""忘掉的痕迹（验收 9）：只记「删过一条」，不留被删内容；同一事件处理两次只留一条。"""

from __future__ import annotations

import json
from datetime import UTC, datetime

import pytest

from server.contexts.governance import events as _events  # noqa: F401 —— 登记事件类型
from server.contexts.governance.adapters.documents import RECORDS, GovernanceDocuments
from server.contexts.governance.application.handlers import FORGOTTEN_TYPE, ForgottenTrail
from server.kernel.events.envelope import EventEnvelope
from server.kernel.scope import OWNER_LABEL, Actor, OwnerId
from server.kernel.storage.memory import MemoryStorage
from tests.fakes.scope import FakeScopeIssuer, scope_for

AT = datetime(2026, 12, 1, 9, tzinfo=UTC)
A = scope_for("own_a")


def _envelope(payload: dict[str, object]) -> EventEnvelope:
    """手造一条「忘掉了」的事件信封。"""
    return EventEnvelope(
        event_id="evt_1", owner_id=OwnerId("own_a"), seq=1, type=FORGOTTEN_TYPE,
        actor=Actor("owner", "own_a"), label=OWNER_LABEL, at=AT, commission_id=None,
        causation_id=None, payload=payload)


def _trail(storage: MemoryStorage) -> ForgottenTrail:
    """造处理器。"""
    issuer = FakeScopeIssuer()
    return ForgottenTrail(storage=lambda: storage, issuer=lambda: issuer)


async def test_forgotten_leaves_one_trace_and_no_content() -> None:
    """调两次只多一条留痕、一条事件；全部文档与事件里找不到被删内容。"""
    storage = MemoryStorage(clock=lambda: AT)
    trail = _trail(storage)
    env = _envelope({"kind": "assertion", "undo_ids": ["und_x"],
                     "secret_value": "我的护照号 E12345678"})
    await trail(env)
    await trail(env)
    rec = await GovernanceDocuments().record(storage.documents, A, "rec_forgot_evt_1")
    assert rec is not None
    assert (rec.kind, rec.action, rec.summary, rec.ref) == (
        "forgotten", "memory.forget", "删过一条记忆", "evt_1")
    assert rec.at == AT and rec.actor == Actor("owner", "own_a")
    page = await storage.documents.query(A, RECORDS, limit=50)
    assert len(page.items) == 1
    events = [e for e in await storage.read(A) if e.type == "governance.Forgotten"]
    assert len(events) == 1
    assert events[0].payload == {"context": "memory", "kind": "assertion",
                                 "cause_event_id": "evt_1"}
    assert events[0].causation_id == "evt_1"
    dumped = json.dumps([d.body for d in page.items], ensure_ascii=False) + json.dumps(
        [e.payload for e in await storage.read(A)], ensure_ascii=False)
    assert "E12345678" not in dumped and "secret_value" not in dumped


async def test_entity_summary() -> None:
    """删的是人或事时用另一句话。"""
    storage = MemoryStorage(clock=lambda: AT)
    await _trail(storage)(_envelope({"kind": "entity"}))
    rec = await GovernanceDocuments().record(storage.documents, A, "rec_forgot_evt_1")
    assert rec is not None and rec.summary == "删过一个记忆里的人或事"


async def test_missing_kind_raises() -> None:
    """载荷里没有 kind 就抛 KeyError，不猜。"""
    storage = MemoryStorage(clock=lambda: AT)
    with pytest.raises(KeyError):
        await _trail(storage)(_envelope({"undo_ids": []}))
