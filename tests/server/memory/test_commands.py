"""记忆命令的测试：经命令总线办成、交回撤回句柄、撤回后数据回到之前；外部内容的规矩。

对应设计稿第 6 节验收 2（命令层）、4（第 29 天撤回）、13，与 Review Focus 第 2、3 条。
"""

from __future__ import annotations

from typing import Any

import anyio
import pytest

from server.contexts.memory.api import PreferenceIsGrant, ProvenanceViolation
from server.contexts.memory.application._assertions import RecordPlan
from server.contexts.memory.forms import (
    CreateEntityInput,
    ImportContactsInput,
    ImportNotesInput,
    RecordInput,
)
from server.kernel.errors import NotFoundError
from server.kernel.gate.ports import Origin, UndoExpired
from server.kernel.scope import EXTERNAL_LABEL
from tests.fakes.gate import R1_REASON
from tests.fakes.sources import FakeContacts

from ._env import BUTLER, A, B, Env

DAY = 86_400
EXTERNAL = {"origin": Origin.EXTERNAL_DERIVED, "labels": [EXTERNAL_LABEL]}
"""管家转述外面读来的内容时派发命令带的来源与标签。"""

VCARD = """BEGIN:VCARD
VERSION:3.0
FN:张三
ORG:甲公司
TEL:13800138000
END:VCARD
"""


async def _person(env: Env, name: str = "张三") -> str:
    """建一个人物实体，交回 id。"""
    result = await env.ok("memory.create_entity", {"kind": "person", "name": name})
    return str(result.data["id"])


async def _fact(env: Env, subject: str, value: str, **extra: Any) -> dict[str, Any]:
    """记一条主人说的职务，交回断言字典。"""
    result = await env.ok("memory.record", {"subject": subject, "predicate": "title",
                                            "value": value, **extra})
    return result.data


async def _values(env: Env, subject: str) -> list[str]:
    """某主语在用断言的值。"""
    return [a.value for a in await env.mem.find(A, subject=subject)]


# ---- 实体 ----


async def test_create_entity_then_undo_forgets_it() -> None:
    """建实体交回句柄；撤回就是忘掉它。"""
    env = Env()
    result = await env.ok("memory.create_entity",
                          {"kind": "person", "name": "张三", "aliases": "老张，小张"})
    assert result.undo is not None
    entity = await env.mem.entity(A, str(result.data["id"]))
    assert entity is not None and entity.aliases == ("老张", "小张")
    await env.undo_it(result)
    assert await env.mem.entity(A, str(result.data["id"])) is None


async def test_update_entity_then_undo_restores_name_and_aliases() -> None:
    """改名字与别名，撤回后旧的回来。"""
    env = Env()
    pid = await _person(env)
    await env.ok("memory.update_entity", {"entity_id": pid, "aliases": "老张"})
    result = await env.ok("memory.update_entity",
                          {"entity_id": pid, "name": "张三丰", "aliases": "张真人"})
    assert (result.data["name"], result.data["aliases"]) == ("张三丰", ["张真人"])
    await env.undo_it(result)
    entity = await env.mem.entity(A, pid)
    assert entity is not None and (entity.name, entity.aliases) == ("张三", ("老张",))


async def test_merge_then_undo_splits_back() -> None:
    """合并后断言都挂在保留者上；撤回后两位各自回到合并前。"""
    env = Env()
    keep, dup = await _person(env), await _person(env)
    await _fact(env, keep, "总监")
    await _fact(env, dup, "顾问")
    result = await env.ok("memory.merge_entities", {"keep_id": keep, "merge_id": dup})
    assert sorted(await _values(env, keep)) == ["总监", "顾问"]
    await env.undo_it(result)
    assert await _values(env, keep) == ["总监"]
    assert await _values(env, dup) == ["顾问"]


# ---- 断言 ----


async def test_record_new_then_undo_forgets_it() -> None:
    """记一条新的：撤回就是忘掉它，修订也没了。"""
    env = Env()
    pid = await _person(env)
    result = await env.ok("memory.record", {"subject": pid, "predicate": "title",
                                            "value": "总监"})
    assert result.undo is not None and result.data["state"] == "active"
    await env.undo_it(result)
    assert await _values(env, pid) == []
    with pytest.raises(NotFoundError):
        await env.mem.ledger.history(A, str(result.data["id"]))


async def test_record_by_name_creates_subject() -> None:
    """给了主语种类时主语是名字：没有就新建，断言挂在它身上。"""
    env = Env()
    result = await env.ok("memory.record", {"subject": "王五", "subject_kind": "person",
                                            "predicate": "city", "value": "杭州"})
    found = await env.mem.entities(A, q="王五")
    assert [e.id for e in found] == [result.data["subject"]]


async def test_record_source_defaults_to_form_submission() -> None:
    """没给来源引用时记成这次表单提交的判定号，来源种类缺省 form。"""
    env = Env()
    pid = await _person(env)
    data = await _fact(env, pid, "总监")
    assert data["source_ref"] == f"form:{env.last_decision()}"
    assert data["source_kind"] == "form"
    given = await _fact(env, pid, "顾问", source_kind="owner_message", source_ref="msg_1")
    assert (given["source_kind"], given["source_ref"]) == ("owner_message", "msg_1")


async def test_record_supersede_then_undo_restores_pending() -> None:
    """主人说的取代待核实的那条；撤回后待核实的回来。"""
    env = Env()
    pid = await _person(env)
    pending = await env.ok("memory.record", {"subject": pid, "predicate": "title",
                                             "value": "经理", "provenance": "pending"},
                           BUTLER, **EXTERNAL)
    result = await env.ok("memory.record", {"subject": pid, "predicate": "title",
                                            "value": "总监"})
    assert result.data["id"] == pending.data["id"]
    assert result.data["provenance"] == "owner_said"
    await env.undo_it(result)
    [back] = await env.mem.find(A, subject=pid)
    assert (back.value, back.provenance) == ("经理", "pending")


async def test_correct_undo_on_day_29_brings_old_value_back() -> None:
    """验收 4：改正后只见新值、修订里有旧值；第 29 天撤回，旧值回来。"""
    env = Env()
    pid = await _person(env)
    asr = await _fact(env, pid, "总监")
    result = await env.ok("memory.correct", {"assertion_id": asr["id"], "new_value": "副总裁"})
    assert result.data["id"] == asr["id"] and result.data["revision_id"] != asr["revision_id"]
    assert await _values(env, pid) == ["副总裁"]
    history = await env.query("memory.history", {"assertion_id": asr["id"]})
    assert [r["value"] for r in history["revisions"]] == ["总监", "副总裁"]
    await env.clock.advance(29 * DAY)
    await env.undo_it(result)
    assert await _values(env, pid) == ["总监"]


async def test_correct_undo_after_30_days_expires() -> None:
    """过了 30 天就撤不回了。"""
    env = Env()
    pid = await _person(env)
    asr = await _fact(env, pid, "总监")
    result = await env.ok("memory.correct", {"assertion_id": asr["id"], "new_value": "副总裁"})
    await env.clock.advance(31 * DAY)
    assert result.undo is not None
    with pytest.raises(UndoExpired):
        await env.undo.undo(A, result.undo.undo_id)


async def test_retract_then_undo_reactivates() -> None:
    """撤回一条：find 不再返回；撤回这次操作后又在用了。"""
    env = Env()
    pid = await _person(env)
    asr = await _fact(env, pid, "总监")
    result = await env.ok("memory.retract", {"assertion_id": asr["id"]})
    assert result.data["state"] == "retracted"
    assert await _values(env, pid) == []
    await env.undo_it(result)
    assert await _values(env, pid) == ["总监"]


async def test_confirm_then_undo_back_to_pending() -> None:
    """证实待核实的一条（证据缺省是这次表单提交）；撤回后又是待核实。"""
    env = Env()
    pid = await _person(env)
    pending = await env.ok("memory.record", {"subject": pid, "predicate": "title",
                                             "value": "经理", "provenance": "pending"},
                           BUTLER, **EXTERNAL)
    result = await env.ok("memory.confirm", {"assertion_id": pending.data["id"]})
    assert result.data["provenance"] == "verified"
    assert result.data["source_ref"] == f"form:{env.last_decision()}"
    await env.undo_it(result)
    [back] = await env.mem.find(A, subject=pid)
    assert back.provenance == "pending"


async def test_forget_is_final_and_not_undoable() -> None:
    """忘掉不交回句柄；之前的撤回句柄还在登记处里，由事件处理器丢弃（见 DiscardForgotten）。"""
    env = Env()
    pid = await _person(env)
    asr = await _fact(env, pid, "总监")
    result = await env.ok("memory.forget", {"assertion_id": asr["id"]})
    assert result.undo is None
    assert await _values(env, pid) == []


# ---- 偏好 ----


async def test_set_preference_new_then_change_then_undo() -> None:
    """新偏好撤回就是忘掉；改过的撤回回到旧值。"""
    env = Env()
    first = await env.ok("memory.set_preference", {"predicate": "pref.briefing",
                                                   "value": "早上七点"})
    second = await env.ok("memory.set_preference", {"predicate": "pref.briefing",
                                                    "value": "早上八点"})
    assert second.data["id"] == first.data["id"]
    await env.undo_it(second)
    assert [p.value for p in await env.mem.preferences(A)] == ["早上七点"]
    await env.undo_it(first)
    assert await env.mem.preferences(A) == []


async def test_set_preference_outward_is_grant() -> None:
    """验收 6：想管对外动作的「别问我」抛 PreferenceIsGrant，不记、不留撤回句柄。"""
    env = Env()
    with pytest.raises(PreferenceIsGrant):
        await env.run("memory.set_preference", {"predicate": "pref.ask",
                                                "value": "别问我", "applies_to": "outward"})
    assert env.undo.entries == {}
    assert await env.mem.preferences(A) == []


# ---- 导入 ----


async def test_import_contacts_file_then_undo_forgets_batch() -> None:
    """导入 vCard 交回句柄；撤回就是整批忘掉。"""
    env = Env()
    fid = await env.file(VCARD, name="c.vcf", content_type="text/vcard")
    result = await env.ok("memory.import_contacts", {"source": "file", "file_id": fid})
    assert str(result.data["batch_id"]).startswith("imp_")
    assert result.data["entities"] == 2  # 张三与甲公司
    await env.undo_it(result)
    assert await env.mem.entities(A) == []


async def test_import_connected_contacts_then_undo() -> None:
    """连了的通讯录导入，撤回后一个不剩。"""
    env = Env()
    book = FakeContacts()
    env.directory.connect("own_a", "contact", book, primary=True)
    book.seed(A, name="李四")
    result = await env.ok("memory.import_contacts", {"source": "connected"})
    assert [e.name for e in await env.mem.entities(A)] == ["李四"]
    await env.undo_it(result)
    assert await env.mem.entities(A) == []


async def test_import_notes_then_undo() -> None:
    """导入笔记能搜到；撤回后搜不到。"""
    env = Env()
    fid = await env.file("下季度把仓库搬到西溪园区。", name="n.md", content_type="text/markdown")
    result = await env.ok("memory.import_notes", {"file_id": fid})
    hits = await env.query("memory.notes", {"q": "西溪园区"})
    assert [h["file_id"] for h in hits["notes"]] == [fid]
    await env.undo_it(result)
    assert (await env.query("memory.notes", {"q": "西溪园区"}))["notes"] == []


# ---- 先登记撤回、再改；失败丢弃 ----


async def test_failure_midway_discards_handle(monkeypatch: pytest.MonkeyPatch) -> None:
    """改到一半抛错：异常原样抛出，登记的句柄被丢弃。"""
    env = Env()
    pid = await _person(env)
    asr = await _fact(env, pid, "总监")
    before = set(env.undo.entries)

    async def boom(*args: Any, **kwargs: Any) -> Any:
        """登记之后、改的中途出错。"""
        assert set(env.undo.entries) - before, "应当先登记撤回再改"
        raise RuntimeError("改到一半")

    monkeypatch.setattr(env.mem.ledger, "correct", boom)
    with pytest.raises(RuntimeError, match="改到一半"):
        await env.run("memory.correct", {"assertion_id": asr["id"], "new_value": "副总裁"})
    assert set(env.undo.entries) == before


async def test_cancel_midway_discards_handle(monkeypatch: pytest.MonkeyPatch) -> None:
    """改到一半被取消：屏蔽取消把句柄丢掉。"""
    env = Env()
    pid = await _person(env)
    before = set(env.undo.entries)

    async def hang(*args: Any, **kwargs: Any) -> Any:
        """一直等下去，直到被取消。"""
        await anyio.sleep_forever()

    monkeypatch.setattr(env.mem.entities_svc, "update", hang)
    with anyio.move_on_after(0.05):
        await env.run("memory.update_entity", {"entity_id": pid, "name": "李四"})
    assert set(env.undo.entries) == before


# ---- 外部内容 ----


async def test_record_external_is_labeled_external_pending() -> None:
    """验收 2（命令层）：外部内容记成 external、待核实；新建的主语也标 external。"""
    env = Env()
    result = await env.ok("memory.record", {"subject": "赵六", "subject_kind": "person",
                                            "predicate": "title", "value": "经理",
                                            "provenance": "pending"}, BUTLER, **EXTERNAL)
    assert result.data["provenance"] == "pending"
    assert result.data["label"]["trust"] == "external"
    [person] = await env.mem.entities(A, q="赵六")
    assert person.label.trust == "external"


async def test_record_external_owner_said_raises_and_writes_nothing() -> None:
    """外部内容声称主人说的：抛 ProvenanceViolation，账本里没有新文档、也没登记撤回。"""
    env = Env()
    with pytest.raises(ProvenanceViolation):
        await env.run("memory.record", {"subject": "赵六", "subject_kind": "person",
                                        "predicate": "title", "value": "经理"},
                      BUTLER, **EXTERNAL)
    assert await env.collections() == {}
    assert env.undo.entries == {}


async def test_record_external_cannot_supersede(monkeypatch: pytest.MonkeyPatch) -> None:
    """外部内容的「新建」不能改已有的：计划是取代时拒绝，已有的不变。"""
    env = Env()
    pid = await _person(env)
    asr = await _fact(env, pid, "总监")

    async def supersede(*args: Any, **kwargs: Any) -> RecordPlan:
        """假装算出来要取代已有的那条。"""
        return RecordPlan("supersede", str(asr["id"]), str(asr["revision_id"]), "active")

    monkeypatch.setattr(env.mem.ledger, "plan_record", supersede)
    before = set(env.undo.entries)
    with pytest.raises(ProvenanceViolation):
        await env.run("memory.record", {"subject": pid, "predicate": "title",
                                        "value": "经理", "provenance": "pending"},
                      BUTLER, **EXTERNAL)
    assert await _values(env, pid) == ["总监"]
    assert set(env.undo.entries) == before


async def test_record_external_existing_returns_unchanged() -> None:
    """外部内容说的与已有的一样：交回已有的那条，内容与出处不变，不加修订。"""
    env = Env()
    pid = await _person(env)
    asr = await _fact(env, pid, "总监")
    result = await env.ok("memory.record", {"subject": pid, "predicate": "title",
                                            "value": "总监", "provenance": "pending"},
                          BUTLER, **EXTERNAL)
    assert (result.data["id"], result.data["revision_id"]) == (asr["id"], asr["revision_id"])
    assert result.data["provenance"] == "owner_said"
    assert len(await env.mem.ledger.history(A, str(asr["id"]))) == 1


async def test_correct_with_external_label_denied_by_r1() -> None:
    """外部标签的改正被闸门 R1 拒，数据不变、处理函数没调。"""
    env = Env()
    pid = await _person(env)
    asr = await _fact(env, pid, "总监")
    result = await env.run("memory.correct", {"assertion_id": asr["id"], "new_value": "经理"},
                           BUTLER, **EXTERNAL)
    assert not result.ok and result.reason == R1_REASON
    assert await _values(env, pid) == ["总监"]


@pytest.mark.parametrize("payload", [{"source": "connected"}, {"file_id": "file_1"}])
async def test_imports_refuse_external_content(payload: dict[str, Any]) -> None:
    """外面来的内容不能导入成主人说的：两种导入都拒，不登记撤回、不写。"""
    env = Env()
    name = "memory.import_notes" if "file_id" in payload else "memory.import_contacts"
    with pytest.raises(ProvenanceViolation):
        await env.run(name, payload, BUTLER, **EXTERNAL)
    assert env.undo.entries == {}
    assert await env.collections() == {}


def test_create_inputs_carry_no_record_id() -> None:
    """声明新建的命令，入参里没有调用方能指定的新记录 id（id 一律由处理函数生成）。"""
    for model in (CreateEntityInput, RecordInput, ImportContactsInput, ImportNotesInput):
        fields = set(model.model_fields)
        assert not fields & {"id", "entity_id", "assertion_id", "batch_id", "revision_id"}
        assert model.model_config.get("extra") == "forbid"


async def test_create_entity_rejects_smuggled_id() -> None:
    """多带一个 entity_id：入参校验不过，什么都不建。"""
    env = Env()
    result = await env.run("memory.create_entity",
                           {"kind": "person", "name": "张三", "entity_id": "ent_x"})
    assert not result.ok
    assert await env.collections() == {}


# ---- 主人隔离与文案 ----


async def test_other_owner_ids_not_found() -> None:
    """B 用 A 的断言 id、实体 id 改、合并、撤回：一律 NotFoundError，A 的数据不变，没留句柄。"""
    env = Env()
    pid, other = await _person(env), await _person(env, "李四")
    asr = await _fact(env, pid, "总监")
    before = dict(env.undo.entries)
    calls: list[tuple[str, dict[str, Any]]] = [
        ("memory.correct", {"assertion_id": asr["id"], "new_value": "经理"}),
        ("memory.retract", {"assertion_id": asr["id"]}),
        ("memory.forget", {"assertion_id": asr["id"]}),
        ("memory.update_entity", {"entity_id": pid, "name": "王五"}),
        ("memory.merge_entities", {"keep_id": pid, "merge_id": other}),
        ("memory.forget_entity", {"entity_id": pid}),
    ]
    for name, payload in calls:
        with pytest.raises(NotFoundError):
            await env.run(name, payload, B)
    assert env.undo.entries == before
    assert await _values(env, pid) == ["总监"]


async def test_summaries_and_titles_carry_no_values() -> None:
    """撤回摘要与闸门摘要（命令标题）里没有值与名字。"""
    env = Env()
    pid = await _person(env, "欧阳锋")
    asr = await _fact(env, pid, "白驼山主")
    await env.ok("memory.correct", {"assertion_id": asr["id"], "new_value": "西毒"})
    await env.ok("memory.set_preference", {"predicate": "pref.tea", "value": "龙井"})
    texts = [e.summary for e in env.undo.entries.values()]
    texts += [d.request.summary for d in env.gate.decisions.values()]
    for secret in ("欧阳锋", "白驼山主", "西毒", "龙井"):
        assert not any(secret in t for t in texts)
