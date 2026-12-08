"""第三版端到端场景 B2：跨隔间必经主人当次确认（R14 压过 R11 长期授权，单次放行不续期）。"""

from __future__ import annotations

from datetime import timedelta
from typing import TYPE_CHECKING

from pydantic import BaseModel, Field

from server.contexts.governance.api import (
    CounterpartyRule,
    GovernanceApi,
    GrantDraft,
    GrantsApi,
    GrantScope,
)
from server.contexts.governance.compartments_api import CompartmentsApi
from server.kernel.commands import CommandBus, CommandContext, CommandResult, CommandSpec
from server.kernel.forms import form_from_model
from server.kernel.gate.ports import EffectClass, Origin
from server.kernel.scope import Actor, Label, OwnerId, Scope, ScopeIssuer
from tests.e2e.v3.conftest import V3World, open_v3_world

if TYPE_CHECKING:
    from pathlib import Path


class _SendToOrgBInput(BaseModel):
    """测试对外发往组织 B 席位的命令入参。"""

    recipient: str = Field(json_schema_extra={"label": {"zh": "接收席位", "en": "Recipient"}})
    summary: str = Field(json_schema_extra={"label": {"zh": "摘要", "en": "Summary"}})


async def test_b2_cross_compartment_stops_at_r14_even_with_standing_grant(
    tmp_path: Path,
) -> None:
    """B2 闭环：即使对目标组织 B 持有有效长期授权，带组织 A 隔间标签仍停在 R14；单次批准只放行一次。"""
    executed: list[str] = []

    async def _send_handler(
        scope: Scope, model: BaseModel, ctx: CommandContext,
    ) -> CommandResult:
        del scope, ctx
        assert isinstance(model, _SendToOrgBInput)
        executed.append(model.summary)
        return CommandResult(ok=True, data={"sent": model.summary})

    send_spec = CommandSpec(
        name="e2e.send_to_org_b",
        input_model=_SendToOrgBInput,
        handler=_send_handler,
        form=form_from_model(_SendToOrgBInput, section="connections"),
        effect=EffectClass.OUTWARD,
        title={"zh": "向组织 B 发送", "en": "Send to org B"},
        target_field="recipient",
    )
    async with open_v3_world(tmp_path, extra_commands=(send_spec,)) as v3_world:
        await _run_b2(v3_world, executed)


async def _run_b2(v3_world: V3World, executed: list[str]) -> None:
    """执行 B2 跨隔间 R14 场景断言。"""
    issuer: ScopeIssuer = v3_world.port(ScopeIssuer)
    comp_api: CompartmentsApi = v3_world.port(CompartmentsApi)
    grants: GrantsApi = v3_world.port(GrantsApi)
    gov: GovernanceApi = v3_world.port(GovernanceApi)
    bus: CommandBus = v3_world.port(CommandBus)

    li_id, li_private, _ = await v3_world.register_person(
        "own_li_b2", display_name="李四", email="li.b2@x.test",
    )
    comp_a = await comp_api.open_compartment(
        li_private,
        realm_id="rlm_b2_a",
        display_name="晨星组织",
        kind="organization",
        binding_id="bnd_a",  # type: ignore[arg-type]
        org_owner_id=OwnerId("own_org_a"),
    )
    comp_b = await comp_api.open_compartment(
        li_private,
        realm_id="rlm_b2_b",
        display_name="远航组织",
        kind="organization",
        binding_id="bnd_b",  # type: ignore[arg-type]
        org_owner_id=OwnerId("own_org_b"),
    )

    # 1. 李四签出一条对组织 B 对等方（peer_org_b）的有效长期授权（30 天）
    draft = await grants.propose(
        li_private,
        GrantDraft(
            scope=GrantScope(
                effect="outward",
                actions=("e2e.send_to_org_b",),
                counterparty_rules=(CounterpartyRule("peer", "peer_org_b", "远航组织复核席位"),),
                conditions=(),
                until=v3_world.clock.now() + timedelta(days=30),
            ),
            summary="允许向远航组织复核席位发送要点",
            source_message_id=None,
        ),
    )
    await grants.confirm(li_private, draft.id)

    # 3. 李四的管家在 B 隔间执行发送，但输入带着 A 组织隔间的源标签 → R14 必须压过 R11 拦停！
    li_b_butler = await issuer.owner(li_id, compartment=comp_b.compartment)
    li_b_butler_actor = Scope(
        owner_id=li_b_butler.owner_id,
        compartment=comp_b.compartment,
        actor=Actor("butler", "butler"),
    )
    label_from_a = Label(comp_a.compartment, "owner")

    first = await bus.dispatch(
        li_b_butler_actor,
        "e2e.send_to_org_b",
        {"recipient": "peer_org_b", "summary": "来自晨星组织 A 的预算要点"},
        origin=Origin.BUTLER_DRAFTED,
        labels=(label_from_a,),
    )
    assert first.ok is False
    assert first.decision_id is not None
    assert executed == []

    # 核对真实闸门判定：规则必须是 R14、结论 confirm、且绝不设久不回自动到期 wait_until
    li_b_owner = await issuer.owner(li_id, compartment=comp_b.compartment)
    pending1 = await gov.pending_decisions(li_b_owner)
    hit1 = next((p for p in pending1 if p.decision_id == first.decision_id), None)
    assert hit1 is not None and hit1.wait_until is None
    doc1 = await v3_world.storage.documents.get(li_b_owner, "governance.decision", first.decision_id)
    assert doc1 is not None
    assert doc1.body["rule"] == "R14"
    assert doc1.body["verdict"] == "confirm"

    # 4. 李四本人当次批准这次跨隔间 → 门后执行恰好执行一次
    resolved = await bus.dispatch(
        li_b_owner,
        "governance.resolve_decision",
        {"decision_id": first.decision_id, "approved": True},
    )
    assert resolved.ok is True
    await v3_world.wait_for(lambda: len(executed) == 1, timeout=3.0)
    assert executed == ["来自晨星组织 A 的预算要点"]

    # 5. 下一次再次把 A 隔间内容带往 B 隔间 → 依然停在 R14（绝不变成永久授权！）
    second = await bus.dispatch(
        li_b_butler_actor,
        "e2e.send_to_org_b",
        {"recipient": "peer_org_b", "summary": "第二次带过去晨星组织 A 的要点"},
        origin=Origin.BUTLER_DRAFTED,
        labels=(label_from_a,),
    )
    assert second.ok is False
    assert second.decision_id is not None
    assert second.decision_id != first.decision_id
    assert len(executed) == 1
    doc2 = await v3_world.storage.documents.get(li_b_owner, "governance.decision", second.decision_id)
    assert doc2 is not None and doc2.body["rule"] == "R14" and doc2.body["verdict"] == "confirm"
    pending2 = await gov.pending_decisions(li_b_owner)
    hit2 = next((p for p in pending2 if p.decision_id == second.decision_id), None)
    assert hit2 is not None and hit2.wait_until is None
