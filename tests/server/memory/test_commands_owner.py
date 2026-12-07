"""记忆命令的两条补充规矩：只有主人能把一条定成「已证实」或还原；主语与谓词可以随手写。

「已证实」只能主人定（管家自己拟的、外面来的都不行）；撤回专用的还原命令同样只认主人或撤回登记处
（来源「主人自己说的」）。管家随手写的主语名字与谓词（「公司」「报价」）归到实体与谓词表上。
"""

from __future__ import annotations

from typing import Any

import pytest

from server.contexts.memory.api import ProvenanceViolation
from server.contexts.memory.domain.model import SELF_ID
from server.kernel.errors import InvalidRequestError
from server.kernel.gate.ports import Origin
from server.kernel.scope import EXTERNAL_LABEL, OWNER_LABEL, Label

from ._env import BUTLER, A, Env

DRAFTED: dict[str, Any] = {"origin": Origin.BUTLER_DRAFTED, "labels": [OWNER_LABEL]}
"""管家自己拟的（没有外部内容）。"""
RELAYED: dict[str, Any] = {"origin": Origin.OWNER_SAID, "labels": [OWNER_LABEL]}
"""管家转述主人亲口说的（撤回登记处派发反向命令也是这样）。"""


async def _pending(env: Env) -> dict[str, Any]:
    """管家记一条待核实的职务，交回断言字典。"""
    result = await env.ok("memory.record", {"subject": "张三", "subject_kind": "person",
                                            "predicate": "title",
                                            "value": "经理", "provenance": "pending"},
                          BUTLER, **DRAFTED)
    return result.data


async def test_butler_cannot_confirm() -> None:
    """管家自己拟的证实被拒，断言仍是待核实；主人本人、转述主人的都能证实。"""
    env = Env()
    first = await _pending(env)
    with pytest.raises(ProvenanceViolation):
        await env.run("memory.confirm", {"assertion_id": first["id"]}, BUTLER, **DRAFTED)
    [still] = await env.mem.find(A, subject=first["subject"])
    assert still.provenance == "pending"
    relayed = await env.ok("memory.confirm", {"assertion_id": first["id"],
                                              "evidence_ref": "msg_9"}, BUTLER, **RELAYED)
    assert relayed.data["provenance"] == "verified"


async def test_butler_cannot_record_verified() -> None:
    """管家自己拟的不能直接以「已证实」记下；主人本人可以。"""
    env = Env()
    with pytest.raises(ProvenanceViolation):
        await env.run("memory.record", {"subject": "张三", "subject_kind": "person",
                                        "predicate": "title",
                                        "value": "经理", "provenance": "verified"},
                      BUTLER, **DRAFTED)
    assert await env.collections() == {}
    made = await env.ok("memory.record", {"subject": "张三", "subject_kind": "person",
                                          "predicate": "title",
                                          "value": "经理", "provenance": "verified"})
    assert made.data["provenance"] == "verified"


async def test_butler_cannot_call_restore_directly() -> None:
    """撤回专用的还原命令：管家自己拟的直接调被拒；经撤回登记处（主人）撤回照常。"""
    env = Env()
    made = await env.ok("memory.record", {"subject": "张三", "subject_kind": "person",
                                          "predicate": "title",
                                          "value": "经理"})
    fixed = await env.ok("memory.correct", {"assertion_id": made.data["id"],
                                            "new_value": "总监"})
    with pytest.raises(ProvenanceViolation):
        await env.run("memory.restore_revision",
                      {"assertion_id": made.data["id"], "revision_id": made.data["revision_id"],
                       "state": "active"}, BUTLER, **DRAFTED)
    entity = made.data["subject"]
    with pytest.raises(ProvenanceViolation):
        await env.run("memory.restore_entity", {"entity_id": entity, "name": "李四"},
                      BUTLER, **DRAFTED)
    await env.undo_it(fixed)
    [back] = await env.mem.find(A, subject=entity)
    assert back.value == "经理"


async def test_subject_by_name_reuses_existing_entity() -> None:
    """没给种类的名字：已有同名的就挂上去（任何种类），不存在时禁止以 person 兜底；「主人」是主人自己。"""
    env = Env()
    org = await env.ok("memory.create_entity", {"kind": "organization", "name": "华辰科技"})
    on_org = await env.ok("memory.record", {"subject": "华辰科技", "predicate": "city",
                                            "value": "杭州"})
    assert on_org.data["subject"] == org.data["id"]
    with pytest.raises(InvalidRequestError):
        await env.run("memory.record", {"subject": "王五", "predicate": "city", "value": "上海"})
    new = await env.ok("memory.record", {"subject": "王五", "subject_kind": "person",
                                         "predicate": "city", "value": "上海"})
    [person] = await env.mem.entities(A, q="王五")
    assert (person.id, person.kind) == (new.data["subject"], "person")
    me = await env.ok("memory.record", {"subject": "主人", "predicate": "current_focus",
                                        "value": "融资"})
    assert me.data["subject"] == SELF_ID


@pytest.mark.parametrize(("written", "stored"), [
    ("公司", "works_at"), ("role", "title"), ("生日", "birthday"), ("报价", "note.报价"),
    ("偏好", "note.偏好"), ("last discussed", "note.last discussed"),
])
async def test_free_predicate_is_normalized(written: str, stored: str) -> None:
    """随手写的谓词归到谓词表；归不上的记成 note.<原文>；「偏好」不会变成主人的偏好。"""
    env = Env()
    made = await env.ok("memory.record", {"subject": "张三", "subject_kind": "person",
                                          "predicate": written,
                                          "value": "某值"})
    assert made.data["predicate"] == stored


async def test_inferred_is_labeled_inferred() -> None:
    """主人记一条推演的：标签可信度是 inferred，不是主人。"""
    env = Env()
    made = await env.ok("memory.record", {"subject": "陈姐", "subject_kind": "person",
                                          "predicate": "生日",
                                          "value": "3月12日", "provenance": "inferred"})
    assert made.data["label"]["trust"] == "inferred"


async def test_correct_accepts_value_field() -> None:
    """改正的入参也收 value（与 PATCH /v2/memory 的体一致）。"""
    env = Env()
    made = await env.ok("memory.record", {"subject": "张三", "subject_kind": "person",
                                          "predicate": "title",
                                          "value": "经理"})
    fixed = await env.ok("memory.correct", {"assertion_id": made.data["id"], "value": "总监"})
    assert fixed.data["value"] == "总监"


async def test_inferred_caller_cannot_correct_or_set_preference() -> None:
    """改正与偏好落成主人说的：用到推演内容的管家调用被拒，值不变；转述主人亲口说的照常。"""
    env = Env()
    first = await _pending(env)
    inferred = {"origin": Origin.BUTLER_DRAFTED,
                "labels": [Label(OWNER_LABEL.compartment, "inferred")]}
    with pytest.raises(ProvenanceViolation):
        await env.run("memory.correct", {"assertion_id": first["id"], "new_value": "总监"},
                      BUTLER, **inferred)
    with pytest.raises(ProvenanceViolation):
        await env.run("memory.set_preference", {"predicate": "pref.briefing", "value": "8点"},
                      BUTLER, **inferred)
    [still] = await env.mem.find(A, subject=first["subject"])
    assert (still.value, still.provenance) == ("经理", "pending")
    assert await env.mem.preferences(A) == []
    fixed = await env.ok("memory.correct", {"assertion_id": first["id"], "new_value": "总监"},
                         BUTLER, **DRAFTED)
    assert fixed.data["provenance"] == "owner_said"


async def test_undo_of_duplicate_record_keeps_later_owner_edit() -> None:
    """外部内容记了一条与已有同值的：不改已有的那条；撤回它也不会抹掉主人之后的改正。"""
    env = Env()
    made = await env.ok("memory.record", {"subject": "张三", "subject_kind": "person",
                                          "predicate": "works_at",
                                          "value": "腾讯"})
    dup = await env.ok("memory.record", {"subject": made.data["subject"],
                                         "predicate": "works_at", "value": "腾讯",
                                         "provenance": "pending"},
                       BUTLER, origin=Origin.EXTERNAL_DERIVED, labels=[EXTERNAL_LABEL])
    assert dup.data["id"] == made.data["id"]
    await env.ok("memory.correct", {"assertion_id": made.data["id"], "new_value": "字节"})
    await env.undo_it(dup)
    [now] = await env.mem.find(A, subject=made.data["subject"])
    assert now.value == "字节"
