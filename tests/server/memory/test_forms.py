"""记忆的表单与查询：本线命令都在「更多」的人与关系一栏、都声明效应与改动类别；查询结果可转 JSON。

对应设计稿第 6 节验收 13：模型关着时照样能看、能改、能忘、能合并（全程只经命令总线与表单）。
"""

from __future__ import annotations

import inspect
import json

from server.contexts.memory.api import MemoryApi
from server.contexts.memory.forms import command_specs
from server.kernel.gate.ports import EffectClass

from ._env import A, Env

EXPECTED: dict[str, tuple[str, bool]] = {
    "memory.create_entity": ("create", True),
    "memory.update_entity": ("modify", True),
    "memory.reclassify_entity": ("modify", True),
    "memory.deactivate_entity": ("modify", True),
    "memory.reactivate_entity": ("modify", True),
    "memory.merge_entities": ("modify", True),
    "memory.unmerge_entities": ("modify", False),
    "memory.record": ("create", True),
    "memory.correct": ("modify", True),
    "memory.confirm": ("modify", True),
    "memory.retract": ("modify", True),
    "memory.forget": ("delete", False),
    "memory.forget_entity": ("delete", False),
    "memory.set_preference": ("modify", True),
    "memory.import_contacts": ("create", True),
    "memory.import_notes": ("create", True),
    "memory.restore_revision": ("modify", False),
    "memory.restore_entity": ("modify", False),
    "memory.forget_import": ("delete", False),
}
"""命令 → （改动类别，是否交回撤回句柄），与计划 Task 7 的表一致。"""

ASSERTION_KEYS = {"id", "subject", "predicate", "predicate_text", "value", "provenance",
                  "source_kind", "source_ref", "confidence", "recorded_at", "state",
                  "revision_id", "label"}


def test_specs_match_plan_table() -> None:
    """每条命令的改动类别与可撤回与计划一致；都是主人地盘、都在人与关系一栏。"""
    env = Env()
    specs = {s.name: s for s in command_specs(env.commands)}
    assert set(specs) == set(EXPECTED)
    for name, (change, undoable) in EXPECTED.items():
        spec = specs[name]
        assert (spec.change, spec.undoable) == (change, undoable), name
        assert spec.effect is EffectClass.OWNER_DOMAIN
        assert spec.form.section == "people"
        assert spec.title["zh"] and spec.title["en"]


def test_forms_all_in_people_section() -> None:
    """验收 13：总线渲染出的表单里，本线全部命令都在 people 栏，字段文案齐备。"""
    env = Env()
    forms = {f.command: f for f in env.bus.forms("zh")}
    assert set(forms) == set(EXPECTED)
    assert all(f.section == "people" for f in forms.values())
    assert all(field.label for f in forms.values() for field in f.fields)
    assert forms["memory.correct"].list_query == "memory.find"
    assert forms["memory.merge_entities"].list_query == "memory.entities"
    entity_field = next(f for f in forms["memory.merge_entities"].fields if f.name == "keep_id")
    assert (entity_field.kind, entity_field.ref) == ("ref", "memory.entity")


def test_forget_forms_say_cannot_undo() -> None:
    """忘掉的两张表单写明「忘掉就是删干净，不能撤回」（中英都写）。"""
    env = Env()
    for locale, phrase in (("zh", "忘掉就是删干净，不能撤回"), ("en", "cannot be undone")):
        forms = {f.command: f for f in env.bus.forms(locale)}
        for name in ("memory.forget", "memory.forget_entity"):
            assert phrase in forms[name].title, (name, locale)


def test_l13_names_match_memory_api() -> None:
    """L13 要的入参名与 MemoryApi 方法参数一致。"""
    env = Env()
    specs = {s.name: s for s in command_specs(env.commands)}
    correct = set(inspect.signature(MemoryApi.correct).parameters) - {"self", "scope"}
    forget = set(inspect.signature(MemoryApi.forget).parameters) - {"self", "scope"}
    assert set(specs["memory.correct"].input_model.model_fields) == correct
    assert set(specs["memory.forget"].input_model.model_fields) == forget
    record = set(specs["memory.record"].input_model.model_fields)
    assert {"subject", "predicate", "value", "provenance", "source_kind", "source_ref",
            "confidence", "valid_from", "valid_to"} <= record


async def test_queries_return_json_ready_dicts() -> None:
    """六条查询的结果都能直接转 JSON，断言带计划列的字段。"""
    env = Env()
    person = await env.ok("memory.create_entity", {"kind": "person", "name": "老张"})
    pid = person.data["id"]
    asr = await env.ok("memory.record", {"subject": pid, "predicate": "title", "value": "总监"})
    await env.ok("memory.set_preference", {"predicate": "pref.briefing", "value": "早上"})
    found = await env.query("memory.find", {"text": "老张"})
    [row] = found["assertions"]
    assert set(row) >= ASSERTION_KEYS
    assert row["predicate_text"] == "职务"
    assert row["label"] == {"trust": "owner", "sensitivity": "normal"}
    entities = await env.query("memory.entities", {"q": "老张"})
    assert [e["id"] for e in entities["entities"]] == [pid]
    one = await env.query("memory.entity", {"entity_id": pid})
    assert one["entity"]["name"] == "老张"
    assert [a["id"] for a in one["assertions"]] == [asr.data["id"]]
    prefs = await env.query("memory.preferences", {})
    assert [p["value"] for p in prefs["preferences"]] == ["早上"]
    history = await env.query("memory.history", {"assertion_id": asr.data["id"]})
    assert [r["value"] for r in history["revisions"]] == ["总监"]
    notes = await env.query("memory.notes", {"q": "什么"})
    for result in (found, entities, one, prefs, history, notes):
        json.dumps(result, ensure_ascii=False)


async def test_find_include_inactive_via_query() -> None:
    """``include_inactive`` 连同旧修订一起看。"""
    env = Env()
    person = await env.ok("memory.create_entity", {"kind": "person", "name": "老张"})
    asr = await env.ok("memory.record", {"subject": person.data["id"], "predicate": "title",
                                         "value": "总监"})
    await env.ok("memory.correct", {"assertion_id": asr.data["id"], "new_value": "副总裁"})
    rows = (await env.query("memory.find", {"subject": person.data["id"],
                                            "include_inactive": True}))["assertions"]
    assert [(r["value"], r["state"]) for r in rows] == [("副总裁", "active"),
                                                        ("总监", "corrected")]


async def test_without_model_view_change_forget_merge() -> None:
    """验收 13：不经模型，只经表单命令与查询，看、改、忘、合并都做得到。"""
    env = Env()
    a = (await env.ok("memory.create_entity", {"kind": "person", "name": "张三"})).data["id"]
    b = (await env.ok("memory.create_entity", {"kind": "person", "name": "张三"})).data["id"]
    asr = await env.ok("memory.record", {"subject": a, "predicate": "city", "value": "杭州"})
    await env.ok("memory.correct", {"assertion_id": asr.data["id"], "new_value": "上海"})
    await env.ok("memory.merge_entities", {"keep_id": a, "merge_id": b})
    seen = (await env.query("memory.find", {"subject": a}))["assertions"]
    assert [r["value"] for r in seen] == ["上海"]
    await env.ok("memory.forget", {"assertion_id": asr.data["id"]})
    assert (await env.query("memory.find", {"subject": a}))["assertions"] == []
    assert [e["id"] for e in (await env.query("memory.entities", {}))["entities"]] == [a]
    assert await env.mem.find(A, subject=a) == []
