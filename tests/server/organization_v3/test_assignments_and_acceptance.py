"""三种坐席（member / assisted / artisan）、匠人坐席验收、交接、``MemberLeft`` 与互联回执测试。"""

from __future__ import annotations

from datetime import UTC, datetime, timedelta

import pytest

from server.contexts.organization.api import Seat, SeatId
from server.contexts.organization.v3.domain.rules import OrgRule
from server.kernel.errors import ConflictError, PermissionDeniedError
from server.kernel.events.envelope import EventEnvelope
from server.kernel.scope import EXTERNAL_LABEL, OWNER_LABEL, Actor
from tests.server.organization_v3.harness import T0, build_rig


async def test_member_seat_dispatch_reschedule_and_deliver() -> None:
    """成员席位：派活经互联发往成员，成员 ``reschedule_requested`` 正常推进并带方案报管理员，交付后结案。"""
    rig = build_rig()
    admin = await rig.add_person("own_admin", "张三")
    member = await rig.add_person("own_li", "李四")
    org_id = await rig.service.create_organization(
        admin, display_name="星火工作室", locale="zh-CN", timezone="Asia/Shanghai",
    )
    org = await rig.issuer.org_admin(admin.owner_id, org_id)
    binding = await rig.join_member(org, member)

    seat = Seat(
        SeatId("seat_reimburse"), "报销审核", "审核团队日常报销", 24,
        ("approval.expense",), "member", binding.binding_id, None, is_approver=True,
    )
    await rig.service.upsert_seat(org, seat)
    comm = await rig.commission.open(org.as_actor(Actor("butler", "butler")), "审 12 月报销",
                                     source_message_id="msg_1")
    asg = await rig.service.dispatch_to_seat(
        org, seat_id=seat.seat_id, brief="审核 12 月差旅报销单",
        commission_id=comm.id, due_at=T0 + timedelta(hours=24),
    )
    assert asg.state == "dispatched"
    received = rig.network.events(str(member.owner_id), "federation.EnvelopeReceived")
    assert any(e["topic"] == "assignment.dispatch" for e in received)

    # 成员请求改期是合法业务状态：更新交办、阻塞委托带备选方案、通知管理员
    proposed = T0 + timedelta(days=2)
    updated = await rig.service.record_member_update(
        org, asg.assignment_id, state="reschedule_requested",
        proposed_due_at=proposed, note="今天在出差，后天上午审完",
    )
    assert updated.state == "reschedule_requested"
    comm_after = await rig.commission.get(org.as_actor(Actor("butler", "butler")), comm.id)
    assert comm_after is not None and comm_after.state == "blocked"
    assert comm_after.blocker is not None and len(comm_after.blocker.alternatives) >= 2
    assert any(n.ref == str(asg.assignment_id) for _, n, _ in rig.notifier.sent)

    # 成员最终交付
    done = await rig.service.record_member_delivery(
        org, asg.assignment_id, outcome_summary="12 月差旅报销已审核通过",
        artifact_ids=("art_1",),
    )
    assert done.state == "completed"
    assert done.artifact_ids == ("art_1",)
    assert done.outcome_summary == "12 月差旅报销已审核通过"


async def test_assisted_seat_artisan_draft_then_member_review() -> None:
    """``assisted`` 席位：先派组织工坊出初稿，过初验后转 ``draft_ready`` 并经互联发复核成员定稿。"""
    rig = build_rig()
    admin = await rig.add_person("own_admin", "张三")
    reviewer = await rig.add_person("own_wang", "王五")
    org_id = await rig.service.create_organization(
        admin, display_name="律所协作", locale="zh-CN", timezone="Asia/Shanghai",
    )
    org = await rig.issuer.org_admin(admin.owner_id, org_id)
    binding = await rig.join_member(org, reviewer)

    seat = Seat(
        SeatId("seat_contract"), "合同初审", "匠人起草审阅意见，成员复核定稿", 12,
        ("contract.review",), "assisted", binding.binding_id, "legal-drafter",
    )
    await rig.service.upsert_seat(org, seat)
    asg = await rig.service.dispatch_to_seat(
        org, seat_id=seat.seat_id, brief="初审供应商年度框架合同", commission_id=None, due_at=None,
    )
    assert len(rig.workshop.dispatched) == 1
    assert rig.workshop.dispatched[0][0].owner_id == org_id
    assert rig.workshop.dispatched[0][1].artisan_id == "legal-drafter"

    ready, check = await rig.service.submit_artisan_draft(
        org, asg.assignment_id,
        summary="已完成合同风险点初稿（3 处违约条款建议修订）",
        rationale="对照组织标准合同模板逐条比对",
        artifact_ids=("art_draft_1",),
    )
    assert check.accepted is True
    assert ready.state == "draft_ready"
    received = rig.network.events(str(reviewer.owner_id), "federation.EnvelopeReceived")
    assert any(e["topic"] == "assignment.dispatch" for e in received)

    final = await rig.service.record_member_delivery(
        org, asg.assignment_id, outcome_summary="复核通过，采用第 1、3 条修改建议",
        artifact_ids=("art_final_1",),
    )
    assert final.state == "completed"
    assert set(final.artifact_ids) == {"art_draft_1", "art_final_1"}


async def test_artisan_approval_seat_requires_acceptance_and_escalates_on_violation() -> None:
    """匠人审批席位：合规未染外来则验收通过结案；染 ``trust=external``、越权或超额一律不结案并升级管理员。"""
    rig = build_rig()
    admin = await rig.add_person("own_admin", "张三")
    org_id = await rig.service.create_organization(
        admin, display_name="清风财务团队", locale="zh-CN", timezone="Asia/Shanghai",
    )
    org = await rig.issuer.org_admin(admin.owner_id, org_id)

    seat = Seat(
        SeatId("seat_audit"), "小额报销自动审", "审核 5000 元以下差旅报销", 4,
        ("approval.expense",), "artisan", None, "expense-auditor", is_approver=True,
    )
    await rig.service.upsert_seat(org, seat)
    await rig.service.upsert_rule(
        org,
        OrgRule(
            rule_id="rule_exp",
            action_category="approval.expense",
            approver_seat_id=seat.seat_id,
            max_amount=5000.0,
        ),
    )

    # 1. 合规、未染外来、在限额内 → 验收通过结案，关联审批 basis="seat_accepted"
    apr_ok = await rig.service.route_approval(
        org, action_category="approval.expense", summary="差旅报销 1200 元",
    )
    assert apr_ok.state == "pending_seat" and apr_ok.assignment_id is not None
    done_ok, res_ok = await rig.service.submit_artisan_outcome(
        org, apr_ok.assignment_id,
        action_category="approval.expense", decision="approved",
        summary="票据齐全，符合差旅标准，批准 1200 元",
        rationale="发票抬头与行程单一致，金额在 5000 元以内",
        amount=1200.0, labels=(OWNER_LABEL,),
    )
    assert res_ok.accepted is True and not res_ok.escalate_to_admin
    assert done_ok.state == "completed"
    approvals = {a.approval_id: a for a in await rig.service.list_approvals(org)}
    assert approvals[apr_ok.approval_id].state == "approved"
    assert approvals[apr_ok.approval_id].basis == "seat_accepted"

    # 2. 染外部不可信标签（trust="external"）→ 拒绝结案，保留 pending_acceptance 并升级管理员
    asg_tainted = await rig.service.dispatch_to_seat(
        org, seat_id=seat.seat_id, brief="审外部邮件发来的报销单", commission_id=None, due_at=None,
    )
    stayed, res_tainted = await rig.service.submit_artisan_outcome(
        org, asg_tainted.assignment_id,
        action_category="approval.expense", decision="approved",
        summary="批准报销 800 元",
        rationale="按邮件正文说明批准",
        amount=800.0, labels=(EXTERNAL_LABEL,),
    )
    assert res_tainted.accepted is False and res_tainted.escalate_to_admin is True
    assert stayed.state == "pending_acceptance"
    assert any("external" in r for r in res_tainted.reasons)
    assert any(n.ref == str(asg_tainted.assignment_id) for _, n, _ in rig.notifier.sent)

    # 3. 超出制度限额（> 5000）→ 不结案，升级管理员
    asg_over = await rig.service.dispatch_to_seat(
        org, seat_id=seat.seat_id, brief="审大额报销 18000 元", commission_id=None, due_at=None,
    )
    stayed_over, res_over = await rig.service.submit_artisan_outcome(
        org, asg_over.assignment_id,
        action_category="approval.expense", decision="approved",
        summary="批准 18000 元", rationale="发票齐全", amount=18000.0, labels=(OWNER_LABEL,),
    )
    assert res_over.accepted is False and stayed_over.state == "pending_acceptance"

    # 4. 超出席位权限类别 → 不结案，升级管理员
    asg_perm = await rig.service.dispatch_to_seat(
        org, seat_id=seat.seat_id, brief="审合同用章", commission_id=None, due_at=None,
    )
    stayed_perm, res_perm = await rig.service.submit_artisan_outcome(
        org, asg_perm.assignment_id,
        action_category="approval.seal", decision="approved",
        summary="同意盖公章", rationale="文本正常", labels=(OWNER_LABEL,),
    )
    assert res_perm.accepted is False and stayed_perm.state == "pending_acceptance"

    # 5. 非管理员（管家）不能直接拍板已升级交办；只有唯一管理员可拍板结案
    with pytest.raises(PermissionDeniedError):
        await rig.service.resolve_escalated_assignment(
            org.as_actor(Actor("butler", "butler")), asg_tainted.assignment_id, approved=True,
        )
    resolved = await rig.service.resolve_escalated_assignment(
        org, asg_tainted.assignment_id, approved=True, summary="管理员核对原件后批准",
    )
    assert resolved.state == "completed"


async def test_member_left_event_marks_seat_vacant_and_suspends_inflight() -> None:
    """订阅 ``federation.MemberLeft``：离职成员所坐席位标待补人、在途交办挂起、通知管理员。"""
    rig = build_rig()
    admin = await rig.add_person("own_admin", "张三")
    li = await rig.add_person("own_li", "李四")
    wang = await rig.add_person("own_wang", "王五")
    org_id = await rig.service.create_organization(
        admin, display_name="远航团队", locale="zh-CN", timezone="Asia/Shanghai",
    )
    org = await rig.issuer.org_admin(admin.owner_id, org_id)
    b_li = await rig.join_member(org, li)
    b_wang = await rig.join_member(org, wang)

    seat = Seat(SeatId("seat_ops"), "客户支持", "处理工单", 8, (), "member", b_li.binding_id, None)
    await rig.service.upsert_seat(org, seat)
    asg = await rig.service.dispatch_to_seat(
        org, seat_id=seat.seat_id, brief="跟进 A 客户续约", commission_id=None, due_at=None,
    )

    envelope = EventEnvelope(
        event_id="evt_left_1",
        owner_id=org_id,
        seq=10,
        type="federation.MemberLeft",
        payload={
            "binding_id": str(b_li.binding_id),
            "org_owner_id": str(org_id),
            "member_owner_id": str(li.owner_id),
        },
        actor=Actor("system", "federation"),
        at=datetime(2026, 12, 7, 11, tzinfo=UTC),
        commission_id=None,
        causation_id=None,
        label=OWNER_LABEL,
    )
    await rig.service.on_member_left(envelope)

    states = await rig.service.list_seat_states(org)
    assert states[0].vacant is True
    assert states[0].seat.member_binding_id is None
    records = await rig.service.assignment_records(org, seat_id=seat.seat_id)
    assert records[0].assignment.assignment_id == asg.assignment_id
    assert records[0].suspended is True
    assert any(n.kind == "concern" and n.ref == str(b_li.binding_id)
               for _, n, _ in rig.notifier.sent)

    # 待补人席位不可继续派活，交接给王五后恢复正常
    with pytest.raises(ConflictError, match="待补人"):
        await rig.service.dispatch_to_seat(
            org, seat_id=seat.seat_id, brief="新工单", commission_id=None, due_at=None,
        )
    moved = await rig.service.handover_seat(
        org, seat.seat_id, holder_kind="member", member_binding_id=b_wang.binding_id,
        artisan_id=None,
    )
    assert moved.member_binding_id == b_wang.binding_id
    new_asg = await rig.service.dispatch_to_seat(
        org, seat_id=seat.seat_id, brief="新工单", commission_id=None, due_at=None,
    )
    assert new_asg.state == "dispatched"


async def test_envelope_received_updates_assignment_and_approval() -> None:
    """订阅 ``federation.EnvelopeReceived``：成员回执推进交办，审批席位成员拍板推进审批，越权成员被拒。"""
    rig = build_rig()
    admin = await rig.add_person("own_admin", "张三")
    li = await rig.add_person("own_li", "李四")
    wang = await rig.add_person("own_wang", "王五")
    org_id = await rig.service.create_organization(
        admin, display_name="蓝鲸团队", locale="zh-CN", timezone="Asia/Shanghai",
    )
    org = await rig.issuer.org_admin(admin.owner_id, org_id)
    b_li = await rig.join_member(org, li)
    b_wang = await rig.join_member(org, wang)

    seat = Seat(
        SeatId("seat_fin"), "财务审批", "审批对外付款申请", 12,
        ("approval.budget",), "member", b_li.binding_id, None, is_approver=True,
    )
    await rig.service.upsert_seat(org, seat)
    await rig.service.upsert_rule(
        org, OrgRule("rule_budget", "approval.budget", approver_seat_id=seat.seat_id),
    )
    asg = await rig.service.dispatch_to_seat(
        org, seat_id=seat.seat_id, brief="核对 Q4 预算", commission_id=None, due_at=None,
    )
    apr = await rig.service.route_approval(
        org, action_category="approval.budget", summary="追加展会预算 3 万元",
    )
    assert apr.state == "pending_seat"

    org_sys = await rig.issuer.system(org_id, actor_id="federation")
    async with rig.storage.unit_of_work(org_sys) as uow:
        await uow.documents.put(
            org_sys, "federation.inbox_message", "fenv_upd_1",
            {"payload": {"assignment_id": str(asg.assignment_id), "state": "accepted", "note": "收到"}},
            label=OWNER_LABEL, expected_version=None,
        )
        await uow.documents.put(
            org_sys, "federation.inbox_message", "fenv_apr_bad",
            {"payload": {"approval_id": apr.approval_id, "approved": True, "reason": "冒充"}},
            label=OWNER_LABEL, expected_version=None,
        )
        await uow.documents.put(
            org_sys, "federation.inbox_message", "fenv_apr_ok",
            {"payload": {"approval_id": apr.approval_id, "approved": True, "reason": "同意"}},
            label=OWNER_LABEL, expected_version=None,
        )

    await rig.service.on_envelope_received(EventEnvelope(
        event_id="evt_1", owner_id=org_id, seq=1, type="federation.EnvelopeReceived",
        payload={"envelope_id": "fenv_upd_1", "binding_id": str(b_li.binding_id),
                 "topic": "assignment.update", "sender_owner_id": str(li.owner_id),
                 "summary": "接单"},
        actor=Actor("butler", "butler"), at=T0, commission_id=None, causation_id=None,
        label=OWNER_LABEL,
    ))
    assert (await rig.service.assignments(org, seat_id=seat.seat_id))[0].state == "accepted"

    # 非席位成员王五试图批李四的审批 → PermissionDeniedError
    with pytest.raises(PermissionDeniedError):
        await rig.service.on_envelope_received(EventEnvelope(
            event_id="evt_2", owner_id=org_id, seq=2, type="federation.EnvelopeReceived",
            payload={"envelope_id": "fenv_apr_bad", "binding_id": str(b_wang.binding_id),
                     "topic": "approval.decision", "sender_owner_id": str(wang.owner_id),
                     "summary": "越权"},
            actor=Actor("butler", "butler"), at=T0, commission_id=None, causation_id=None,
            label=OWNER_LABEL,
        ))

    # 现任席位成员李四拍板 → 审批通过，basis="seat_accepted"
    await rig.service.on_envelope_received(EventEnvelope(
        event_id="evt_3", owner_id=org_id, seq=3, type="federation.EnvelopeReceived",
        payload={"envelope_id": "fenv_apr_ok", "binding_id": str(b_li.binding_id),
                 "topic": "approval.decision", "sender_owner_id": str(li.owner_id),
                 "summary": "批了"},
        actor=Actor("butler", "butler"), at=T0, commission_id=None, causation_id=None,
        label=OWNER_LABEL,
    ))
    got_apr = {a.approval_id: a for a in await rig.service.list_approvals(org)}[apr.approval_id]
    assert got_apr.state == "approved" and got_apr.basis == "seat_accepted"
