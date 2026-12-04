"""关系版图的命令、查询与「更多」兜底（N5 设计稿 6.1 第 4、11、16 条）。"""

from __future__ import annotations

from datetime import timedelta

import pytest

from server.contexts.memory.api import ProvenanceViolation
from server.contexts.memory.application.map_commands import MapCommands
from server.contexts.memory.forms_map import UnlinkInput, map_command_specs
from server.kernel.commands import CommandContext
from server.kernel.errors import NotFoundError, PermissionDeniedError
from server.kernel.gate.ports import EffectClass, Origin
from server.kernel.scope import EXTERNAL_LABEL, OWNER_LABEL
from tests.server.memory._env import BUTLER, A, B, Env


def _ctx(origin: Origin) -> CommandContext:
    """直接调处理函数用的来历（主人可信度的数据）。"""
    return CommandContext(labels=(OWNER_LABEL,), origin=origin, decision_id="dec_t",
                          idempotency_key=None)


async def _people(env: Env, *names: str) -> list[str]:
    """建几个人，交回 id。"""
    out = []
    for name in names:
        r = await env.ok("memory.create_entity", {"kind": "person", "name": name})
        out.append(r.data["id"])
    return out


async def _record(env: Env, subject: str, predicate: str, value: str) -> str:
    """主人记一条，交回断言 id。"""
    r = await env.ok("memory.record", {"subject": subject, "predicate": predicate,
                                       "value": value, "provenance": "owner_said"})
    return str(r.data["id"])


def test_forms_and_effects() -> None:
    """四条命令都有表单、在人与关系一栏、效应是主人地盘；只有「连上」「裁决」可撤回。"""
    specs = {s.name: s for s in map_command_specs(MapCommands(service=None, undo=None))}  # type: ignore[arg-type]
    assert set(specs) == {"memory.link", "memory.unlink", "memory.resolve_contradiction",
                          "memory.reopen_contradiction"}
    for spec in specs.values():
        assert spec.form.section == "people" and spec.effect == EffectClass.OWNER_DOMAIN
    assert specs["memory.link"].change == "create" and specs["memory.link"].undoable
    assert not specs["memory.unlink"].undoable


async def test_link_and_undo() -> None:
    """主人连上：关联里出现，带 relation_id；撤回这次连上，关联没了。"""
    env = Env(relation_map=True)
    zhou, li = await _people(env, "老周", "老李")
    done = await env.ok("memory.link", {"subject_id": zhou, "predicate": "rel.colleague",
                                        "object_id": li, "note": "一起做过项目"})
    rels = (await env.query("memory.related", {"entity_id": zhou, "hops": 1}))["relations"]
    assert [(r["object_name"], r["relation_id"]) for r in rels] == [
        ("老李", done.data["relation_id"])]
    await env.undo_it(done)
    assert (await env.query("memory.related", {"entity_id": zhou}))["relations"] == []
    assert await env.mem.find(A, text="一起做过项目") == []


async def test_link_refuses_external() -> None:
    """外面来的内容引出的「连上」不办。"""
    env = Env(relation_map=True)
    zhou, li = await _people(env, "老周", "老李")
    with pytest.raises(ProvenanceViolation):
        await env.run("memory.link", {"subject_id": zhou, "predicate": "rel.rival",
                                      "object_id": li}, scope=BUTLER,
                      labels=[EXTERNAL_LABEL], origin=Origin.BUTLER_DRAFTED)
    assert (await env.query("memory.related", {"entity_id": zhou}))["relations"] == []


async def test_unlink_derived_suppresses() -> None:
    """断开推演边：不再出，之后再提到也不推出来；主人连的边断开就撤回那条断言。"""
    env = Env(relation_map=True)
    zhou, li = await _people(env, "老周", "老李")
    await _record(env, zhou, "履历", "以前和老李在一个组")
    (rel,) = (await env.query("memory.related", {"entity_id": zhou, "hops": 1}))["relations"]
    await env.ok("memory.unlink", {"relation_id": rel["relation_id"]})
    assert (await env.query("memory.related", {"entity_id": zhou}))["relations"] == []
    await _record(env, zhou, "履历", "后来又和老李合作")
    assert (await env.query("memory.related", {"entity_id": zhou}))["relations"] == []
    done = await env.ok("memory.link", {"subject_id": zhou, "predicate": "rel.friend",
                                        "object_id": li})
    await env.ok("memory.unlink", {"relation_id": done.data["relation_id"]})
    assert (await env.mem.ledger.get(A, done.data["assertion_id"])).state == "retracted"


async def test_owner_only_and_isolation() -> None:
    """断开、裁决只许主人；别的主人 404。"""
    env = Env(relation_map=True)
    zhou, li = await _people(env, "老周", "老李")
    done = await env.ok("memory.link", {"subject_id": zhou, "predicate": "rel.friend",
                                        "object_id": li})
    denied = await env.run("memory.unlink", {"relation_id": done.data["relation_id"]},
                           scope=BUTLER, origin=Origin.BUTLER_DRAFTED)
    assert not denied.ok, denied
    with pytest.raises(PermissionDeniedError):
        await MapCommands(service=lambda: env.mem, undo=lambda: env.undo).unlink(BUTLER, UnlinkInput(relation_id=done.data["relation_id"]),
                                      _ctx(Origin.BUTLER_DRAFTED))
    with pytest.raises(NotFoundError):
        await env.run("memory.unlink", {"relation_id": done.data["relation_id"]}, scope=B)


async def test_resolve_keep_then_undo_day_29_reopens() -> None:
    """留「宁远」：另一条撤回、矛盾了结；第 29 天撤回这次裁决，矛盾重开。"""
    env = Env(relation_map=True)
    (zhang,) = await _people(env, "老张")
    a = await _record(env, zhang, "works_at", "华辰")
    b = await _record(env, zhang, "works_at", "宁远")
    (c,) = (await env.query("memory.contradictions", {}))["contradictions"]
    assert {x["value"] for x in c["assertions"]} == {"华辰", "宁远"} and c["subject_name"] == "老张"
    done = await env.ok("memory.resolve_contradiction", {"contradiction_id": c["id"],
                                                          "keep_assertion_id": b})
    assert (await env.mem.ledger.get(A, a)).state == "retracted"
    (closed,) = (await env.query("memory.contradictions", {"state": "resolved"}))[
        "contradictions"]
    assert closed["kept_assertion_id"] == b
    await env.clock.advance(timedelta(days=29).total_seconds())
    await env.undo_it(done)
    rows = (await env.query("memory.contradictions", {"state": "all"}))["contradictions"]
    assert [(x["id"], x["state"]) for x in rows] == [(c["id"], "open")]  # 同一处重开，不另起 id


async def test_resolve_both_right_and_undo() -> None:
    """「两种说法都对」：了结；撤回后重开。"""
    env = Env(relation_map=True)
    (zhang,) = await _people(env, "老张")
    await _record(env, zhang, "city", "北京")
    await _record(env, zhang, "city", "上海")
    (c,) = (await env.query("memory.contradictions", {}))["contradictions"]
    done = await env.ok("memory.resolve_contradiction", {"contradiction_id": c["id"]})
    assert (await env.query("memory.contradictions", {}))["contradictions"] == []
    await env.undo_it(done)
    assert len((await env.query("memory.contradictions", {}))["contradictions"]) == 1
