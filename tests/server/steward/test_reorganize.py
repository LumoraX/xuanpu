"""模型驱动「信息重新整理」服务、HTTP 接口与管家工具的测试。"""

from __future__ import annotations

import json
from typing import Any, cast

import httpx

import server.composition.agenda as agenda_comp
import server.composition.memory as memory_comp
import server.composition.steward as steward_comp
import server.composition.workshop as workshop_comp
import tests.fakes.composition_filler as filler_comp
from server.api import create_app
from server.composition import Composer, import_event_modules
from server.contexts.memory.api import MemoryApi
from server.contexts.steward.api import ReorganizeAction, ReorganizeApi
from server.contexts.steward.application.acting import BUTLER
from server.contexts.steward.application.planner import REORGANIZE_MEMORY, REPLY
from server.contexts.steward.application.reorganize import ReorganizeService
from server.contexts.vault.api import VaultApi
from server.kernel.commands import CommandBus
from server.kernel.models.ports import ModelGateway
from server.kernel.storage.ports import OwnerInventory, Storage
from tests.fakes.models import UNCONFIGURED, ScriptedModel, reply
from tests.fakes.scope import scope_for
from tests.server.steward.harness import model_reply, tool_call
from tests.server.steward.turn_rig import rig, say, understand
from tests.server.test_v1_wiring import config

A = scope_for("own_a")

def _compose_with_model(model: ScriptedModel) -> Composer:
    """用真实 memory/agenda/workshop(vault)/steward 组合并注入内存存储与可控模型网关。"""
    import_event_modules()
    full = config()
    composer = Composer(full.v1, server=full)
    memory_comp.compose(composer)
    agenda_comp.compose(composer)
    workshop_comp.compose(composer)
    steward_comp.compose(composer)
    filler_comp.compose(composer)
    composer._ports[ModelGateway] = model
    composer.provide(OwnerInventory, composer.port(Storage))
    composer.finish()
    return composer


async def test_reorganize_plan_honors_custom_instruction_and_apply_executes_undoably() -> None:
    """自定义提示词传入模型；执行 promote_to_document / reclassify / deactivate 全链路可撤回。"""
    model = ScriptedModel()
    composer = _compose_with_model(model)
    bus = cast("CommandBus", composer.port(CommandBus))
    mem = cast("MemoryApi", composer.port(MemoryApi))
    vault = cast("VaultApi", composer.port(VaultApi))
    reorg = cast("ReorganizeService", composer.port(ReorganizeApi))

    # 造出被误分类成 person 的三条脏数据
    doc_ent = (await bus.dispatch(A, "memory.create_entity", {
        "kind": "person", "name": "壁仞项目第一阶段《03-需求规格》",
    })).data["id"]
    org_ent = (await bus.dispatch(A, "memory.create_entity", {
        "kind": "person", "name": "壁仞科技",
    })).data["id"]
    noise_ent = (await bus.dispatch(A, "memory.create_entity", {
        "kind": "person", "name": "临时草稿碎片",
    })).data["id"]

    plan_payload = {
        "summary": "识别出 1 份项目文档、1 家公司和 1 条无效碎片。",
        "actions": [
            {
                "kind": "promote_to_document",
                "entity_id": doc_ent,
                "document_name": "03-需求规格",
                "matter_title": "壁仞项目",
                "folder": "第一阶段",
                "attributes": {"阶段": "第一阶段"},
                "reason": "属于壁仞项目第一阶段的需求规格文档",
            },
            {
                "kind": "reclassify",
                "entity_id": org_ent,
                "new_kind": "organization",
                "reason": "壁仞科技是公司而非自然人",
            },
            {
                "kind": "deactivate",
                "entity_id": noise_ent,
                "reason": "无意义碎片",
            },
            {
                "kind": "deactivate",
                "entity_id": "ent_hallucinated_999",
                "reason": "编造的 id 应被代码过滤",
            },
        ],
    }
    model.script = [reply(json.dumps(plan_payload, ensure_ascii=False))]

    custom_prompt = "把壁仞项目第一阶段的书名号文档整理到壁仞项目下，公司归为组织，碎片停用。"
    preview = await reorg.plan_view(A, instruction=custom_prompt)

    # 自定义提示词确实传给了模型
    assert custom_prompt in str(model.calls[0].request.messages[-1]["content"])
    # 编造的 id 被过滤掉，仅保留 3 条有效建议，且补全了 current_name/current_kind
    assert len(preview["actions"]) == 3
    assert preview["actions"][0]["current_name"] == "壁仞项目第一阶段《03-需求规格》"
    assert preview["actions"][0]["current_kind"] == "person"

    actions = [
        ReorganizeAction.model_validate({
            k: v for k, v in item.items()
            if k not in ("current_name", "current_kind", "keep_name", "merge_name")
        })
        for item in preview["actions"]
    ]
    outcome = await reorg.apply(A, actions)
    assert len(outcome["applied"]) == 3
    assert outcome["failed"] == []
    assert len(outcome["undo_ids"]) >= 4

    # 1. 文档实体已转为 document，改名并绑定项目和资料库 Markdown 文件，阶段属性落入断言
    updated_doc = await mem.entity(A, doc_ent)
    assert updated_doc is not None
    assert updated_doc.kind == "document"
    assert updated_doc.name == "03-需求规格"
    assert updated_doc.matter_ref is not None
    assert updated_doc.file_ref is not None
    loaded = await vault.get(A, updated_doc.file_ref)
    assert loaded.ref.folder == "第一阶段"
    file_content = loaded.data.decode("utf-8")
    assert "壁仞项目" in file_content and "第一阶段" in file_content
    doc_assertions = await mem.find(A, subject=doc_ent)
    assert any(a.predicate == "note.阶段" and a.value == "第一阶段" for a in doc_assertions)

    # 2. 公司实体已改为 organization
    updated_org = await mem.entity(A, org_ent)
    assert updated_org is not None and updated_org.kind == "organization"

    # 3. 碎片实体已停用，不再出现在默认实体列表中
    updated_noise = await mem.entity(A, noise_ent)
    assert updated_noise is not None and updated_noise.state == "inactive"
    default_ids = {e.id for e in await mem.entities(A)}
    assert noise_ent not in default_ids

    # 4. 限定单个 entity_id 时只返回涉及该实体的动作，过滤掉无关实体动作
    model.script = [reply(json.dumps({
        "summary": "仅整理目标实体",
        "actions": [
            {"kind": "reclassify", "entity_id": org_ent, "new_kind": "organization", "reason": "目标"},
            {"kind": "reclassify", "entity_id": doc_ent, "new_kind": "matter", "reason": "无关实体应过滤"},
        ],
    }, ensure_ascii=False))]
    scoped = await reorg.plan_view(A, instruction="整理该公司", entity_id=org_ent)
    assert [a["entity_id"] for a in scoped["actions"]] == [org_ent]

    # 5. 管家身份不能代为执行 merge
    butler_merge = await reorg.apply(
        A.as_actor(BUTLER),
        [ReorganizeAction(kind="merge", keep_id=doc_ent, merge_id=org_ent, reason="合并")],
    )
    assert butler_merge["applied"] == []
    assert len(butler_merge["failed"]) == 1


async def test_reorganize_http_routes_plan_apply_and_unconfigured_503(world: Any) -> None:
    """HTTP /v2/memory/reorganize/plan 与 /apply 正常工作，模型未配置时诚实返回 503。"""
    model = ScriptedModel()
    composer = _compose_with_model(model)
    bus = cast("CommandBus", composer.port(CommandBus))
    ent_id = (await bus.dispatch(A, "memory.create_entity", {
        "kind": "person", "name": "壁仞科技",
    })).data["id"]

    app = create_app(world.platform, composer=composer)
    headers = {"X-Test-Owner": "own_a"}
    async with httpx.AsyncClient(
        transport=httpx.ASGITransport(app=app), base_url="http://xuanpu",
    ) as client:
        # 未配置模型时返回 503
        model.info = UNCONFIGURED
        unconf = await client.post(
            "/v2/memory/reorganize/plan", headers=headers, json={"instruction": "整理公司"})
        assert unconf.status_code == 503

        # 配置模型后预览并执行
        model.info = ScriptedModel().info
        model.script = [reply(json.dumps({
            "summary": "将壁仞科技调整为组织",
            "actions": [{
                "kind": "reclassify", "entity_id": ent_id,
                "new_kind": "organization", "reason": "公司名称",
            }],
        }, ensure_ascii=False))]
        planned = await client.post(
            "/v2/memory/reorganize/plan", headers=headers, json={"instruction": "整理公司"})
        assert planned.status_code == 200
        body = planned.json()
        assert len(body["actions"]) == 1

        action = {
            k: v for k, v in body["actions"][0].items()
            if k not in ("current_name", "current_kind", "keep_name", "merge_name")
        }
        applied = await client.post(
            "/v2/memory/reorganize/apply", headers=headers, json={"actions": [action]})
        assert applied.status_code == 200
        assert len(applied.json()["applied"]) == 1


async def test_butler_reorganize_memory_tool_preview_and_apply() -> None:
    """管家对话工具 reorganize_memory 支持预览和执行。"""
    composer = _compose_with_model(ScriptedModel())
    bus = cast("CommandBus", composer.port(CommandBus))
    mem = cast("MemoryApi", composer.port(MemoryApi))
    vault = cast("VaultApi", composer.port(VaultApi))
    ent_id = (await bus.dispatch(A, "memory.create_entity", {
        "kind": "person", "name": "壁仞科技",
    })).data["id"]

    reorg_model = ScriptedModel(script=[
        reply(json.dumps({
            "summary": "1 条建议",
            "actions": [{
                "kind": "reclassify", "entity_id": ent_id,
                "new_kind": "organization", "reason": "公司应归为组织",
            }],
        }, ensure_ascii=False)),
        reply(json.dumps({
            "summary": "1 条建议",
            "actions": [{
                "kind": "reclassify", "entity_id": ent_id,
                "new_kind": "organization", "reason": "公司应归为组织",
            }],
        }, ensure_ascii=False)),
    ])
    reorg = ReorganizeService(
        model=lambda: reorg_model, memory=lambda: mem, bus=lambda: bus, vault=lambda: vault)

    r = rig(reorganize=reorg)
    msg = await say(r, "帮我把公司名字从人物里整理出来")
    r.w.model.script = [
        model_reply(understand(literal=msg.text, goal="整理记忆实体")),
        model_reply(tool_call(REORGANIZE_MEMORY, instruction="把公司整理到组织", apply=False)),
        model_reply(tool_call(REORGANIZE_MEMORY, instruction="把公司整理到组织", apply=True)),
        model_reply(tool_call(REPLY, text="已帮你整理完成。", claims=[])),
    ]
    out = await r.runner.run(A, msg)
    assert "整理完成" in out.reply.text
    ent = await mem.entity(A, ent_id)
    assert ent is not None and ent.kind == "organization"
