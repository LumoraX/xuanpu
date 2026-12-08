"""实体分类扩展（document）、改类、软停用与恢复、旧数据兼容与禁止 person 兜底的测试。"""

from __future__ import annotations

import pytest

from server.contexts.memory.domain.model import SELF_ID, entity_from
from server.kernel.errors import InvalidRequestError
from server.kernel.scope import OWNER_LABEL

from ._env import A, Env


async def test_document_entity_refs_and_constraints() -> None:
    """文档实体允许绑定 matter_ref 与 file_ref；非文档不允许 file_ref，人/组织不允许 matter_ref。"""
    env = Env()
    doc = await env.ok("memory.create_entity", {
        "kind": "document",
        "name": "03-需求规格说明书",
        "matter_ref": "mt_biren",
        "file_ref": "fil_spec_03",
    })
    assert doc.data["kind"] == "document"
    assert doc.data["state"] == "active"
    assert doc.data["matter_ref"] == "mt_biren"
    assert doc.data["file_ref"] == "fil_spec_03"

    with pytest.raises(InvalidRequestError):
        await env.run("memory.create_entity", {
            "kind": "person", "name": "张三", "matter_ref": "mt_1",
        })
    with pytest.raises(InvalidRequestError):
        await env.run("memory.create_entity", {
            "kind": "matter", "name": "壁仞项目", "file_ref": "fil_1",
        })


async def test_reclassify_entity_and_undo() -> None:
    """误建为 person 的实体可调整为 document 并绑定事项与文件，撤回后完整还原。"""
    env = Env()
    wrong = await env.ok("memory.create_entity", {
        "kind": "person", "name": "壁仞项目第一阶段《03-需求规格》",
    })
    eid = wrong.data["id"]
    moved = await env.ok("memory.reclassify_entity", {
        "entity_id": eid,
        "kind": "document",
        "name": "03-需求规格",
        "matter_ref": "mt_biren",
        "file_ref": "fil_03",
    })
    assert moved.data["kind"] == "document"
    assert moved.data["name"] == "03-需求规格"
    assert moved.data["matter_ref"] == "mt_biren"
    assert moved.data["file_ref"] == "fil_03"

    # 改类为 organization 时未传引用字段会自动清空 matter_ref/file_ref
    as_org = await env.ok("memory.reclassify_entity", {
        "entity_id": eid,
        "kind": "organization",
    })
    assert as_org.data["kind"] == "organization"
    assert as_org.data["matter_ref"] is None
    assert as_org.data["file_ref"] is None

    # 两次撤回回到最初状态
    await env.undo_it(as_org)
    mid = await env.mem.entity(A, eid)
    assert mid is not None
    assert (mid.kind, mid.matter_ref, mid.file_ref) == ("document", "mt_biren", "fil_03")

    await env.undo_it(moved)
    back = await env.mem.entity(A, eid)
    assert back is not None
    assert (back.kind, back.name, back.matter_ref, back.file_ref) == (
        "person", "壁仞项目第一阶段《03-需求规格》", None, None,
    )


async def test_deactivate_and_reactivate_entity_filtering_and_undo() -> None:
    """停用实体后从默认列表与默认检索隐藏，include_inactive 可见，恢复或撤回后重新参与检索。"""
    env = Env()
    org = await env.ok("memory.create_entity", {"kind": "organization", "name": "旧合作方"})
    oid = org.data["id"]
    await env.ok("memory.record", {"subject": oid, "predicate": "city", "value": "北京"})

    off = await env.ok("memory.deactivate_entity", {"entity_id": oid})
    assert off.data["state"] == "inactive"

    # 默认查询与检索不包含停用实体及其断言
    default_list = (await env.query("memory.entities", {}))["entities"]
    assert all(e["id"] != oid for e in default_list)
    assert (await env.query("memory.entities", {"q": "旧合作方"}))["entities"] == []
    assert (await env.query("memory.find", {"text": "北京"}))["assertions"] == []

    # include_inactive 可见，按 entity_id 详情查询也可见
    with_inactive = (await env.query("memory.entities", {"include_inactive": True}))["entities"]
    assert any(e["id"] == oid and e["state"] == "inactive" for e in with_inactive)
    detail = await env.query("memory.entity", {"entity_id": oid})
    assert detail["entity"]["state"] == "inactive"
    assert len(detail["assertions"]) == 1

    # 恢复后重新出现在默认列表和检索中
    on = await env.ok("memory.reactivate_entity", {"entity_id": oid})
    assert on.data["state"] == "active"
    assert any(e["id"] == oid for e in (await env.query("memory.entities", {}))["entities"])
    assert len((await env.query("memory.find", {"text": "北京"}))["assertions"]) == 1

    # 撤回恢复 -> 回到 inactive
    await env.undo_it(on)
    ent = await env.mem.entity(A, oid)
    assert ent is not None and ent.state == "inactive"


async def test_self_entity_cannot_be_deactivated_or_reclassified() -> None:
    """主人自己（ent_self）不可停用或改类。"""
    env = Env()
    await env.ok("memory.record", {"subject": "self", "predicate": "city", "value": "上海"})
    with pytest.raises(InvalidRequestError):
        await env.run("memory.deactivate_entity", {"entity_id": SELF_ID})
    with pytest.raises(InvalidRequestError):
        await env.run("memory.reclassify_entity", {"entity_id": SELF_ID, "kind": "person"})


def test_legacy_entity_body_defaults_state_and_file_ref() -> None:
    """历史库里缺 state 与 file_ref 的实体文档可平滑读回为 active。"""
    legacy = {
        "kind": "person",
        "name": "老朋友",
        "aliases": [],
        "external_refs": [],
        "matter_ref": None,
        "merged_into": None,
        "created_at": "2026-01-01T00:00:00.000000+00:00",
        "undo_ids": [],
        "merge_moves": [],
        "merged_aliases": [],
    }
    rec = entity_from("ent_legacy", legacy, OWNER_LABEL)
    assert rec.state == "active"
    assert rec.file_ref is None
