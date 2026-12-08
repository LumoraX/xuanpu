"""管家主动发现组织/人物信息不全时的后台补全与组织自动归位测试。"""

from __future__ import annotations

from datetime import UTC, datetime

from server.contexts.memory.api import AssertionDraft, Entity
from server.contexts.steward.adapters.documents import StewardDocuments
from server.contexts.steward.inquiry.adapters.permits import current
from server.contexts.steward.inquiry.application.check import subject_fields
from server.contexts.steward.inquiry.domain.gaps import (
    GapFacts,
    ProfileGap,
    clean_org_candidates,
    judge_gap,
)
from server.contexts.steward.inquiry.domain.model import Inquiry
from server.kernel.scope import OWNER_LABEL
from tests.server.steward.harness import model_reply
from tests.server.steward.inquiry.composed import NOW, page
from tests.server.steward.inquiry.turns import Bits, turn_world
from tests.server.steward.turn_rig import A, answer, turn, understand

BIREN_MSG = "壁仞项目，实际为 壁仞科技 公司下的 金融科技智能体项目"
U_BIREN = "https://www.birentech.com/about"
U_PERSON = "https://www.qcc.com/biren-zhangwei"


async def _butler_cards(b: Bits) -> list[object]:
    """取出对话中所有带 InquiryCard 的管家消息卡片。"""
    docs = StewardDocuments(lambda: b.r.w.storage, clock=lambda: b.r.w.clock.now)
    msgs = await docs.recent(A, limit=50)
    return [c for m in msgs if m.role == "butler"
            for c in m.cards if type(c).__name__ == "InquiryCard"]


def test_clean_org_candidates_ignores_industry_modifier_in_project_name() -> None:
    """「金融科技智能体项目」里的「金融科技」不应误当独立公司；显式抽取时只用领会的组织。"""
    assert clean_org_candidates(BIREN_MSG) == ("壁仞科技",)
    assert clean_org_candidates(BIREN_MSG, ("壁仞科技",)) == ("壁仞科技",)


def test_rule9_profile_gap_and_subject_fields() -> None:
    """纯陈述句带空档案缺口时命中规则 9（后台自动查证），非后缀组织与人物均显式带种类。"""
    gap = ProfileGap("壁仞科技", "organization")
    v = judge_gap(GapFacts(owner_text=BIREN_MSG, organizations=("壁仞科技",), profile_gaps=(gap,)))
    assert (v.kind, v.urgency, v.rule, v.background, v.subject, v.subject_kind) == (
        "gap", "now", 9, True, "壁仞科技", "organization"
    )
    assert not v.outside

    v_off = judge_gap(GapFacts(owner_text=BIREN_MSG, organizations=("壁仞科技",),
                               search_connected=False, profile_gaps=(gap,)))
    assert (v_off.kind, v_off.urgency, v_off.rule, v_off.announce) == ("no_outside", "lead", 9, False)

    inq_org = Inquiry(
        id="inq_1", kind="once", urgency="now", trigger="gap", question="了解壁仞基础信息",
        subject="壁仞", aspect="简介", terms=("壁仞 简介",), state="open", opened_at=NOW,
        max_searches=3, subject_kind="organization", background=True,
    )
    assert subject_fields(inq_org) == {"subject": "壁仞", "subject_kind": "organization"}

    inq_person = Inquiry(
        id="inq_2", kind="once", urgency="now", trigger="gap", question="了解张伟背景",
        subject="张伟", aspect="背景", terms=("张伟 壁仞科技",), state="open", opened_at=NOW,
        max_searches=3, subject_kind="",
    )
    assert subject_fields(inq_person) == {"subject": "张伟", "subject_kind": "person"}


async def test_declarative_org_auto_files_links_and_enriches_in_background() -> None:
    """陈述句提到新公司「壁仞科技」：自动登记组织并关联项目，后台主动补全公开资料且不重复搜。"""
    from typing import Any

    from pydantic import BaseModel, ConfigDict, Field

    from server.kernel.commands import CommandContext, CommandResult, CommandSpec
    from server.kernel.forms import form_from_model
    from server.kernel.gate.ports import EffectClass
    from server.kernel.scope import Scope

    class CreateEntityStub(BaseModel):
        """假 ``memory.create_entity`` 入参。"""

        model_config = ConfigDict(extra="allow")
        kind: str = Field(json_schema_extra={"label": {"zh": "种类", "en": "Kind"}})
        name: str = Field(json_schema_extra={"label": {"zh": "名字", "en": "Name"}})

    b = turn_world(
        results={"壁仞科技": [U_BIREN]},
        pages={U_BIREN: page(U_BIREN, "壁仞科技聚焦通用智能计算与国产 GPU 芯片研发|GPU芯片")},
    )
    created_entities: list[dict[str, Any]] = []

    async def create_entity(scope: Scope, payload: BaseModel, ctx: CommandContext) -> CommandResult:
        """模拟真实生产环境中 ``memory.create_entity`` 在记忆里新建实体。"""
        assert isinstance(payload, CreateEntityStub)
        eid = f"ent_created_{len(created_entities) + 1}"
        created_entities.append(payload.model_dump())
        await b.r.w.memory.add_entity(
            scope, Entity(eid, payload.kind, payload.name, (), OWNER_LABEL))  # type: ignore[arg-type]
        return CommandResult(ok=True, data={"id": eid})

    b.r.w.bus.register(CommandSpec(
        name="memory.create_entity", input_model=CreateEntityStub, handler=create_entity,
        form=form_from_model(CreateEntityStub, section="people"),
        effect=EffectClass.OWNER_DOMAIN, title={"zh": "建实体", "en": "Create entity"},
        change="create", undoable=False,
    ))

    await turn(b.r, BIREN_MSG, [
        model_reply(understand(matter_hint="壁仞项目", organizations=["壁仞科技"])),
        answer("已更新项目名称并登记壁仞科技。"),
    ])
    await b.r.w.events.idle()

    # 1. 记忆已新建壁仞科技组织实体并记录与壁仞项目的归属（owner_said）
    assert any(c["kind"] == "organization" and c["name"] == "壁仞科技" for c in created_entities)
    orgs = await b.r.w.memory.entities(A, kind="organization", q="壁仞科技")
    assert any(e.name == "壁仞科技" for e in orgs)
    org_facts = await b.r.w.memory.find(A, subject=orgs[0].id)
    assert any(a.predicate in ("相关项目", "note.相关项目") and a.value == "壁仞项目"
               and a.provenance == "owner_said" for a in org_facts)

    # 2. 管家后台自动发起查证并落为待核实（subject_kind=organization）
    assert any("壁仞科技" in q for q in b.spy.queries)
    assert not any("金融科技" in q for q in b.spy.queries)
    assert len(b.memory.records) == 1
    rec_payload, rec_labels, rec_actor = b.memory.records[0]
    assert rec_payload["subject"] == "壁仞科技"
    assert rec_payload["subject_kind"] == "organization"
    assert rec_payload["provenance"] == "pending"
    assert rec_payload["source_kind"] == "observation"
    assert rec_payload["source_ref"] == U_BIREN
    assert any(lab.trust == "external" for lab in rec_labels)
    assert rec_actor == "butler"
    assert b.memory.confirms == []

    # 3. 查到结果后推送带 InquiryCard 的消息与 digest 通知，且本轮临时许可已撤销
    assert len(await _butler_cards(b)) == 1
    assert len(b.r.w.notifier.sent) == 1
    assert await current(b.r.w.storage.documents, A, b.r.w.clock.now) is None
    rows = await b.inquiries()
    assert len(rows) == 1 and rows[0]["state"] == "resolved"

    # 4. 再次提到壁仞科技时去重，不再重复检索
    prev_queries = list(b.spy.queries)
    await turn(b.r, "壁仞科技下周要开会", [
        model_reply(understand(organizations=["壁仞科技"])),
        answer("好的，记下了。"),
    ])
    await b.r.w.events.idle()
    assert b.spy.queries == prev_queries


async def test_contextual_person_triggers_background_enrichment_but_bare_person_does_not() -> None:
    """带公开职业语境的新人物自动后台查证；孤立单名或私事不触发外网检索。"""
    b = turn_world(
        results={"张伟": [U_PERSON], "老张": [U_PERSON], "老王": [U_PERSON]},
        pages={U_PERSON: page(U_PERSON, "张伟任壁仞科技首席架构师|首席架构师")},
    )
    # 先把壁仞科技标记为已有基础档案，验证只针对新人物张伟补全
    ent = Entity("ent_biren", "organization", "壁仞科技", (), OWNER_LABEL)
    await b.r.w.memory.add_entity(A, ent)
    await b.r.w.memory.record(A, AssertionDraft(
        subject=ent.id, predicate="简介", value="国产 GPU 芯片企业",
        provenance="verified", source_kind="conversation", source_ref="m0", label=OWNER_LABEL,
    ))

    # 孤立人物「老张」：无组织/职业语境，不应搜索
    await turn(b.r, "今天跟老张吃了顿饭", [
        model_reply(understand(people=["老张"])),
        answer("好的。"),
    ])
    await b.r.w.events.idle()
    assert b.spy.queries == []

    # 私事话题：即便同句带公司名也严禁外网检索
    await turn(b.r, "老王在壁仞科技工作，昨天住院了", [
        model_reply(understand(people=["老王"], organizations=["壁仞科技"])),
        answer("希望他早日康复。"),
    ])
    await b.r.w.events.idle()
    assert b.spy.queries == []

    # 带公开职业语境的人物「张伟」：自动后台检索公开职业背景
    await turn(b.r, "下周对接壁仞科技的张伟，他是架构师", [
        model_reply(understand(people=["张伟"], organizations=["壁仞科技"])),
        answer("记下了。"),
    ])
    await b.r.w.events.idle()
    assert b.spy.queries == ["张伟 壁仞科技"]
    assert len(b.memory.records) == 1
    payload, _, _ = b.memory.records[0]
    assert payload["subject"] == "张伟"
    assert payload["subject_kind"] == "person"
    assert payload["provenance"] == "pending"


async def test_background_gap_respects_budget_and_stays_quiet_when_empty() -> None:
    """快到用量上限或未查到有效结果时，管家主动后台补全保持静默不打扰。"""
    b = turn_world(results={"云帆科技": [U_BIREN]}, pages={U_BIREN: page(U_BIREN, "简介|ok")})
    b.r.w.budget.current = "near_cap"
    await turn(b.r, "下月启动云帆科技的合作项目", [
        model_reply(understand(organizations=["云帆科技"])),
        answer("好的。"),
    ])
    await b.r.w.events.idle()
    assert b.spy.queries == []
    assert b.r.w.notifier.sent == []
    assert await _butler_cards(b) == []
    assert [e.payload["reason"] for e in await b.events("steward.InquiryShelved")] == ["budget"]

    # 搜索返回空结果时：静默结束，不发「没查到」打扰消息
    b2 = turn_world(results={})
    await turn(b2.r, "下月启动星辰科技的合作项目", [
        model_reply(understand(organizations=["星辰科技"])),
        answer("好的。"),
    ])
    await b2.r.w.events.idle()
    assert any("星辰科技" in q for q in b2.spy.queries)
    assert b2.r.w.notifier.sent == []
    assert await _butler_cards(b2) == []
    rows = await b2.inquiries()
    assert len(rows) == 1 and rows[0]["state"] == "resolved" and rows[0]["findings"] == []


def test_clean_org_candidates_respects_private_health_places() -> None:
    """涉及私事时医院不作为公开组织候选。"""
    assert clean_org_candidates("老周去协和医院看病", private=True) == ()
    assert datetime(2026, 12, 7, tzinfo=UTC).tzinfo is not None
