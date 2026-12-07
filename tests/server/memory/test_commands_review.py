"""合并评审要求的几条主人闸：主人的话不被外面的线索吞掉；管家凭推演不能撤、忘、并、改主人说过的；
「已证实」不能靠自报来源伪造；从文件导入只收主人本人。
"""

from __future__ import annotations

from dataclasses import replace
from typing import Any

import pytest

from server.contexts.memory.api import ProvenanceViolation
from server.kernel.gate.ports import Origin
from server.kernel.scope import EXTERNAL_LABEL, OWNER_LABEL, Label

from ._env import BUTLER, A, Env

INFERRED_LABEL = Label(OWNER_LABEL.compartment, "inferred")
GUESS: dict[str, Any] = {"origin": Origin.BUTLER_DRAFTED, "labels": [INFERRED_LABEL]}
"""管家凭自己的推演。"""
FORGED: dict[str, Any] = {"origin": Origin.OWNER_SAID, "labels": [INFERRED_LABEL]}
"""管家自报「主人说的」，用到的却是推演。"""
EXTERNAL: dict[str, Any] = {"origin": Origin.EXTERNAL_DERIVED, "labels": [EXTERNAL_LABEL]}


async def _owner_fact(env: Env, subject: str = "张三", value: str = "经理") -> dict[str, Any]:
    """主人亲手记一条职务。"""
    return (await env.ok("memory.record", {"subject": subject, "subject_kind": "person",
                                           "predicate": "title", "value": value})).data


async def test_owner_statement_upgrades_external_clue() -> None:
    """外面来的待核实「总监」在先，主人再说「总监」：升成主人说的、主人标签；撤回后回到线索。"""
    env = Env()
    clue = await env.ok("memory.record", {"subject": "张三", "subject_kind": "person",
                                          "predicate": "title",
                                          "value": "总监", "provenance": "pending"},
                        BUTLER, **EXTERNAL)
    said = await env.ok("memory.record", {"subject": clue.data["subject"],
                                          "predicate": "title", "value": "总监"})
    assert said.data["id"] == clue.data["id"]
    assert (said.data["provenance"], said.data["label"]["trust"]) == ("owner_said", "owner")
    await env.undo_it(said)
    [back] = await env.mem.find(A, subject=clue.data["subject"])
    assert (back.provenance, back.label.trust) == ("pending", "external")


async def test_lower_provenance_same_value_stays_existing() -> None:
    """外面来的同值线索遇上主人说的：原样交回主人那条，不降级。"""
    env = Env()
    mine = await _owner_fact(env)
    again = await env.ok("memory.record", {"subject": mine["subject"], "predicate": "title",
                                           "value": "经理", "provenance": "pending"},
                         BUTLER, **EXTERNAL)
    assert (again.data["revision_id"], again.data["provenance"]) == (mine["revision_id"],
                                                                     "owner_said")


@pytest.mark.parametrize("command", ["memory.retract", "memory.forget"])
async def test_butler_guess_cannot_retract_or_forget_owner_fact(command: str) -> None:
    """管家凭推演撤回或忘掉主人说的：拒绝，那条原样在用；外面来的线索它可以撤。"""
    env = Env()
    mine = await _owner_fact(env)
    with pytest.raises(ProvenanceViolation):
        await env.run(command, {"assertion_id": mine["id"]}, BUTLER, **GUESS)
    [still] = await env.mem.find(A, subject=mine["subject"])
    assert still.id == mine["id"] and still.state == "active"
    clue = await env.ok("memory.record", {"subject": mine["subject"], "predicate": "city",
                                          "value": "杭州", "provenance": "inferred"},
                        BUTLER, **GUESS)
    await env.ok(command, {"assertion_id": clue.data["id"]}, BUTLER, **GUESS)


async def test_butler_guess_cannot_touch_owner_entities() -> None:
    """管家凭推演忘掉、合并、改名主人建的或有主人断言的实体：一律拒绝。"""
    env = Env()
    keep = await env.ok("memory.create_entity", {"kind": "person", "name": "张三"})
    other = (await _owner_fact(env, subject="张小三"))["subject"]
    for name, payload in (
            ("memory.forget_entity", {"entity_id": other}),
            ("memory.merge_entities", {"keep_id": keep.data["id"], "merge_id": other}),
            ("memory.update_entity", {"entity_id": keep.data["id"], "name": "李四"})):
        with pytest.raises(ProvenanceViolation):
            await env.run(name, payload, BUTLER, **GUESS)
    assert [e.name for e in await env.mem.entities(A, kind="person")] == ["张三", "张小三"]


async def test_forged_owner_origin_cannot_confirm() -> None:
    """管家自报来源「主人说的」却带推演标签：不能把自己的猜测证实。"""
    env = Env()
    guess = await env.ok("memory.record", {"subject": "张三", "subject_kind": "person",
                                           "predicate": "title",
                                           "value": "总监", "provenance": "inferred"},
                         BUTLER, **GUESS)
    with pytest.raises(ProvenanceViolation):
        await env.run("memory.confirm", {"assertion_id": guess.data["id"],
                                         "evidence_ref": "msg_1"}, BUTLER, **FORGED)
    [still] = await env.mem.find(A, subject=guess.data["subject"])
    assert still.provenance == "inferred"


async def test_file_import_only_by_owner() -> None:
    """资料库没交回文件标签时，从文件导入只收主人本人：管家转述主人的话也不行（分不清文件来历）。

    资料库交回了标签时管家也能导入，见 ``test_import_labels.py``。
    """
    env = Env()
    fid = await env.file("BEGIN:VCARD\nVERSION:3.0\nFN:张三\nEND:VCARD\n", name="c.vcf",
                         content_type="text/vcard")
    original = env.vault.get

    async def unlabelled(scope: Any, file_id: str, *, version: int | None = None) -> Any:
        """原样取内容，去掉标签（模拟不交回标签的资料库）。"""
        return replace(await original(scope, file_id, version=version), label=None)

    env.vault.get = unlabelled  # type: ignore[method-assign]
    relayed = {"origin": Origin.OWNER_SAID, "labels": [OWNER_LABEL]}
    for name, payload in (("memory.import_contacts", {"source": "file", "file_id": fid}),
                          ("memory.import_notes", {"file_id": fid})):
        with pytest.raises(ProvenanceViolation):
            await env.run(name, payload, BUTLER, **relayed)
    assert await env.collections() == {}
    await env.ok("memory.import_contacts", {"source": "file", "file_id": fid})
