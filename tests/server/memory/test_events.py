"""记忆事件载荷的测试：每种事件都能随事务落库并读回；多余字段、取值不合都拒绝。"""

from __future__ import annotations

from typing import Any

import pytest
from pydantic import ValidationError

from server.contexts.memory import events
from server.kernel.events.registry import registered
from server.kernel.scope import OWNER_LABEL
from server.kernel.storage.memory import MemoryStorage
from tests.fakes.scope import scope_for

PAYLOADS: dict[str, dict[str, Any]] = {
    "memory.EntityCreated": {"entity_id": "ent_1", "kind": "person"},
    "memory.EntityMerged": {"entity_id": "ent_1", "merged_id": "ent_2"},
    "memory.EntityUnmerged": {"entity_id": "ent_1", "merged_id": "ent_2"},
    "memory.EntityForgotten": {"entity_id": "ent_1"},
    "memory.AssertionRecorded": {"assertion_id": "asr_1", "subject_id": "ent_1",
                                 "provenance": "pending", "is_preference": False},
    "memory.AssertionCorrected": {"assertion_id": "asr_1", "revision_id": "rev_2"},
    "memory.AssertionVerified": {"assertion_id": "asr_1", "revision_id": "rev_2"},
    "memory.AssertionRetracted": {"assertion_id": "asr_1", "revision_id": "rev_2"},
    "memory.AssertionRestored": {"assertion_id": "asr_1", "revision_id": "rev_1"},
    "memory.AssertionForgotten": {"kind": "assertion", "target_id": "asr_1",
                                  "undo_ids": ["und_1", "und_2"]},
    "memory.ImportCompleted": {"batch_id": "imp_1", "kind": "contacts", "entities": 3,
                               "assertions": 5, "notes": 0},
}


def test_all_event_types_registered_to_this_module() -> None:
    """十一种事件都登记在 ``server.contexts.memory.events`` 的模型上。"""
    assert events.__name__ == "server.contexts.memory.events"
    for name in PAYLOADS:
        assert registered(name).__module__ == events.__name__


async def test_each_event_appends_and_reads_back() -> None:
    """每种事件随一个事务落库，读回来的载荷与写进去的一样。"""
    store, scope = MemoryStorage(), scope_for()
    async with store.unit_of_work(scope) as uow:
        for name, payload in PAYLOADS.items():
            uow.events.append(name, payload, label=OWNER_LABEL)
    got = await store.read(scope)
    assert [(e.type, e.payload) for e in got] == list(PAYLOADS.items())


@pytest.mark.parametrize("name", sorted(PAYLOADS))
async def test_extra_field_rejected_and_rolled_back(name: str) -> None:
    """载荷多一个字段（比如值或名字）就拒绝，整个事务回滚。"""
    store, scope = MemoryStorage(), scope_for()
    with pytest.raises(ValidationError):
        async with store.unit_of_work(scope) as uow:
            uow.events.append(name, {**PAYLOADS[name], "value": "老张的电话"},
                              label=OWNER_LABEL)
    assert await store.read(scope) == []


@pytest.mark.parametrize(("name", "field", "bad"), [
    ("memory.EntityCreated", "kind", "planet"),
    ("memory.AssertionRecorded", "provenance", "rumor"),
    ("memory.AssertionForgotten", "kind", "batch"),
    ("memory.ImportCompleted", "kind", "photos"),
])
async def test_literal_fields_checked(name: str, field: str, bad: str) -> None:
    """取值受限的字段给了不认识的值就拒绝。"""
    store, scope = MemoryStorage(), scope_for()
    with pytest.raises(ValidationError):
        async with store.unit_of_work(scope) as uow:
            uow.events.append(name, {**PAYLOADS[name], field: bad}, label=OWNER_LABEL)


def test_forgotten_carries_kind_for_governance() -> None:
    """治理只读「忘掉了」事件的 ``kind``：这个字段必须在，且只取 assertion / entity。"""
    model = registered("memory.AssertionForgotten")
    assert "kind" in model.model_fields
    with pytest.raises(ValidationError):
        model.model_validate({"target_id": "asr_1", "undo_ids": []})
