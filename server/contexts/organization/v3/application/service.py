"""组织上下文第三版核心服务 ``OrganizationService``（实现 ``OrganizationApi`` 与 ``OrgAdminVerifier``）。

核心规则（W4-0 契约稿第 3.2、6.1、14 节；O2 设计稿第 2、5 节）：
- ``create_organization`` 依次调 ``OwnerDirectory.create_organization``、``create_shadow_tenant``
  （当控制面存储可用时）、写组织 ``OwnerProfile(kind="organization")``、调
  ``MembershipRegistry.create_admin_binding``、落 ``organization.profile(admin_owner_id=creator_id)``，
  并在组织侧与个人侧各记一条 ``organization.OrganizationCreated``；
- ``verify_admin`` 与 ``list_managed`` 同时核对 ``organization.profile.admin_owner_id`` 与
  ``MembershipRegistry`` 的活跃管理员绑定；
- 所有 ``org_scope`` 方法先核主人是 ``kind="organization"``（否则 ``InvalidRequestError``），执行者是
  ``Actor("owner", ...)`` 时核其为唯一管理员（否则 ``NotOrgAdminError``，403）。
"""

from __future__ import annotations

from dataclasses import replace
from datetime import datetime
from typing import TYPE_CHECKING, Any, Literal

from server.contexts.organization.api import Assignment, AssignmentId, Goal, GoalId, Seat, SeatId
from server.contexts.organization.events import (
    GoalRetired,
    GoalSet,
    OrganizationCreated,
    SeatHandedOver,
    SeatUpserted,
)
from server.contexts.organization.v3.adapters.documents import (
    GOAL_COLLECTION,
    PROFILE_COLLECTION,
    PROFILE_DOC_ID,
    RULE_COLLECTION,
    SEAT_COLLECTION,
    SUBSCRIPTION_COLLECTION,
    AssignmentRecord,
    OrgApprovalRecord,
    OrgDocuments,
    OrgProfileDoc,
    goal_to_body,
    profile_to_body,
    rule_to_body,
    seat_to_body,
    subscription_to_body,
)
from server.contexts.organization.v3.application.approvals import ApprovalRouter
from server.contexts.organization.v3.application.assignments import (
    AssignmentFlow,
    MemberUpdateState,
)
from server.contexts.organization.v3.application.external_events import (
    ExternalEventTrigger,
    ExternalTriggerOutcome,
)
from server.contexts.organization.v3.domain.goals import (
    check_active_goal_quota,
    filter_goals_for_member,
    sort_active_goals,
    validate_goal,
)
from server.contexts.organization.v3.domain.rules import (
    EventSubscription,
    OrgRule,
    validate_rule,
    validate_subscription,
)
from server.contexts.organization.v3.domain.seats import SeatState, apply_handover, validate_seat
from server.kernel.errors import InvalidRequestError, NotFoundError, PermissionDeniedError
from server.kernel.federation.ports import BindingId
from server.kernel.owner.ports import OwnerProfile
from server.kernel.owner.profiles import (
    Preferences,
    ProfileStore,
    validate_locale,
    validate_timezone,
)
from server.kernel.owner.shadow_tenant import create_shadow_tenant
from server.kernel.scope import (
    OWNER_LABEL,
    Label,
    ManagedOrgSummary,
    NotOrgAdminError,
    OwnerId,
    OwnerInactive,
    new_owner_id,
)

if TYPE_CHECKING:
    from collections.abc import Callable, Mapping

    from server.contexts.organization.api import SeatHolderKind
    from server.contexts.organization.v3.domain.acceptance import AcceptanceResult, ArtisanDecision
    from server.contexts.steward.commission.api import CommissionApi
    from server.contexts.workshop.api import WorkshopApi
    from server.kernel.events.envelope import EventEnvelope
    from server.kernel.federation.ports import FederationOutbox, MembershipRegistry
    from server.kernel.notify.ports import Notifier
    from server.kernel.owner.directory import OwnerDirectory
    from server.kernel.owner.ports import OwnerProfiles
    from server.kernel.scope import Scope, ScopeIssuer
    from server.kernel.storage.controlplane.store import ControlPlaneStore
    from server.kernel.storage.ports import Storage

_MAX_ORG_NAME = 200
_INBOX_COLLECTION = "federation.inbox_message"


class OrganizationService:
    """组织上下文真实现：同时满足 ``OrganizationApi`` 与 ``OrgAdminVerifier``。"""

    def __init__(
        self,
        *,
        storage: Callable[[], Storage],
        directory: Callable[[], OwnerDirectory],
        profiles: Callable[[], OwnerProfiles],
        issuer: Callable[[], ScopeIssuer],
        membership: Callable[[], MembershipRegistry],
        outbox: Callable[[], FederationOutbox | None] = lambda: None,
        workshop: Callable[[], WorkshopApi | None] = lambda: None,
        notifier: Callable[[], Notifier | None] = lambda: None,
        commission: Callable[[], CommissionApi | None] = lambda: None,
        control: Callable[[], ControlPlaneStore | None] = lambda: None,
        clock: Callable[[], datetime],
        max_active_goals: int = 5,
    ) -> None:
        """注入存储、主人目录、资料、作用域签发器、互联与可选协作端口。"""
        self._storage = storage
        self._directory = directory
        self._profiles = profiles
        self._issuer = issuer
        self._membership = membership
        self._outbox = outbox
        self._control = control
        self._clock = clock
        self._max_active_goals = max_active_goals
        self._docs = OrgDocuments(storage)
        self._assignments = AssignmentFlow(
            docs=self._docs,
            clock=clock,
            outbox=outbox,
            workshop=workshop,
            notifier=notifier,
            commission=commission,
        )
        self._approvals = ApprovalRouter(
            docs=self._docs,
            assignments=self._assignments,
            outbox=outbox,
            notifier=notifier,
            clock=clock,
        )
        self._external = ExternalEventTrigger(
            docs=self._docs,
            approvals=self._approvals,
            commission=commission,
        )
        # 仅作同步提示（如管家扩展 planner_tools）：真权限校验一律读持久化存储
        self._known_orgs: set[OwnerId] = set()

    def is_known_org(self, owner_id: OwnerId) -> bool:
        """进程内已知组织提示（用于管家扩展同步判断是否给组织工具）。"""
        return owner_id in self._known_orgs

    # ---- OrgAdminVerifier ----

    async def verify_admin(self, person_owner_id: OwnerId, org_owner_id: OwnerId) -> bool:
        """同时核对 ``organization.profile.admin_owner_id`` 与 ``MembershipRegistry`` 活跃管理员绑定。"""
        try:
            org_sys = await self._issuer().system(org_owner_id, actor_id="organization")
        except (OwnerInactive, NotFoundError):
            return False
        profile = await self._docs.get_profile(org_sys)
        if profile is None or profile.admin_owner_id != person_owner_id:
            return False
        bindings = await self._membership().list_bindings(org_sys, state="active")
        return any(
            b.role == "admin"
            and b.state == "active"
            and b.org_owner_id == org_owner_id
            and b.member_owner_id == person_owner_id
            for b in bindings
        )

    async def list_managed(self, person_owner_id: OwnerId) -> tuple[ManagedOrgSummary, ...]:
        """返回这位个人主人现任唯一管理员的全部组织玄圃。"""
        try:
            person_sys = await self._issuer().system(person_owner_id, actor_id="organization")
        except (OwnerInactive, NotFoundError):
            return ()
        bindings = await self._membership().list_bindings(person_sys, state="active")
        managed: list[ManagedOrgSummary] = []
        seen: set[OwnerId] = set()
        for binding in bindings:
            if binding.role != "admin" or binding.member_owner_id != person_owner_id:
                continue
            if binding.org_owner_id in seen:
                continue
            if not await self.verify_admin(person_owner_id, binding.org_owner_id):
                continue
            seen.add(binding.org_owner_id)
            org_sys = await self._issuer().system(binding.org_owner_id, actor_id="organization")
            doc = await self._docs.get_profile(org_sys)
            display = binding.org_peer.display_name if doc is None else doc.display_name
            managed.append(ManagedOrgSummary(
                org_owner_id=binding.org_owner_id,
                display_name=display,
                binding_id=str(binding.binding_id),
            ))
        return tuple(managed)

    # ---- 内部守卫 ----

    async def _require_org(self, org_scope: Scope) -> OrgProfileDoc:
        """核主人是组织；执行者是主人本人时须为唯一管理员，否则抛 ``NotOrgAdminError``（403）。"""
        prof = await self._profiles().profile(org_scope)
        if prof.kind != "organization":
            raise InvalidRequestError("只能在组织玄圃里调用")
        self._known_orgs.add(org_scope.owner_id)
        doc = await self._docs.get_profile(org_scope)
        if doc is None:
            raise NotFoundError("组织档案不存在")
        if org_scope.actor.kind == "owner":
            if org_scope.actor.id != str(doc.admin_owner_id):
                raise NotOrgAdminError(f"{org_scope.actor.id} 不是这家组织的管理员")
            if not await self.verify_admin(OwnerId(org_scope.actor.id), org_scope.owner_id):
                raise NotOrgAdminError(f"{org_scope.actor.id} 的组织管理员绑定未生效")
        return doc

    def _require_admin_actor(self, org_scope: Scope) -> None:
        """只许组织唯一管理员亲手执行的管理操作（禁管家或外来代理）。"""
        if org_scope.actor.kind != "owner":
            raise PermissionDeniedError("只有组织唯一管理员本人可以执行该管理操作")

    # ---- OrganizationApi ----

    async def create_organization(self, creator_scope: Scope, *, display_name: str,
                                  locale: str, timezone: str) -> OwnerId:
        """个人主人新建一家组织玄圃，自己成为唯一管理员；交回组织的 ``OwnerId``。"""
        creator_profile = await self._profiles().profile(creator_scope)
        if creator_profile.kind != "person":
            raise InvalidRequestError("只有个人主人能新建组织玄圃")
        if creator_scope.actor.kind != "owner":
            raise PermissionDeniedError("只有个人主人本人能新建组织玄圃")
        name = display_name.strip()
        if not name or len(name) > _MAX_ORG_NAME:
            raise InvalidRequestError(f"组织名不能为空且 ≤ {_MAX_ORG_NAME} 字")
        validate_locale(locale)
        validate_timezone(timezone)

        now = self._clock()
        org_id = new_owner_id()
        await self._directory().create_organization(org_id, now=now)
        control = self._control()
        if control is not None:
            await create_shadow_tenant(control, org_id, now=now)

        org_sys = await self._issuer().system(org_id, actor_id="organization")
        profile_store = ProfileStore(self._storage())
        org_owner_profile = OwnerProfile(
            owner_id=org_id,
            display_name=name,
            email=None,
            locale=locale,
            timezone=timezone,
            kind="organization",
        )
        # 先落组织 OwnerProfile(kind="organization")，供后续互联绑定与资料查询读取
        async with self._storage().unit_of_work(org_sys) as uow:
            await profile_store.create(uow, org_sys, org_owner_profile, Preferences())

        binding = await self._membership().create_admin_binding(
            org_sys, admin_owner_id=creator_scope.owner_id,
        )
        org_doc = OrgProfileDoc(
            org_owner_id=org_id,
            admin_owner_id=creator_scope.owner_id,
            admin_binding_id=binding.binding_id,
            display_name=name,
            locale=locale,
            timezone=timezone,
            created_at=now,
        )
        created_event = OrganizationCreated(
            org_owner_id=str(org_id),
            creator_owner_id=str(creator_scope.owner_id),
            display_name=name,
        ).model_dump(mode="json")

        async with self._storage().unit_of_work(org_sys) as uow:
            await uow.documents.put(
                org_sys, PROFILE_COLLECTION, PROFILE_DOC_ID, profile_to_body(org_doc),
                label=OWNER_LABEL, expected_version=None,
            )
            uow.events.append("organization.OrganizationCreated", created_event, label=OWNER_LABEL)

        # 个人侧也留痕一行（O2 设计稿第 5.3 节）
        async with self._storage().unit_of_work(creator_scope) as uow:
            uow.events.append("organization.OrganizationCreated", created_event, label=OWNER_LABEL)

        self._known_orgs.add(org_id)
        return org_id

    async def list_seats(self, org_scope: Scope) -> list[Seat]:
        """全部席位，按名字排序。"""
        await self._require_org(org_scope)
        states = await self._docs.list_seats(org_scope)
        return sorted((s.seat for s in states), key=lambda s: (s.name, s.seat_id))

    async def list_seat_states(self, org_scope: Scope) -> list[SeatState]:
        """全部席位状态（含待补人标记），按名字排序。"""
        await self._require_org(org_scope)
        states = await self._docs.list_seats(org_scope)
        return sorted(states, key=lambda s: (s.seat.name, s.seat.seat_id))

    async def upsert_seat(self, org_scope: Scope, seat: Seat) -> Seat:
        """按 ``seat_id`` 新建或修改席位。"""
        await self._require_org(org_scope)
        validate_seat(seat)
        existing = await self._docs.get_seat(org_scope, seat.seat_id)
        expected = None if existing is None else existing[1]
        state = SeatState(seat=seat, vacant=False, vacant_reason=None)
        ev = SeatUpserted(seat_id=str(seat.seat_id), name=seat.name,
                          holder_kind=seat.holder_kind).model_dump(mode="json")
        async with self._storage().unit_of_work(org_scope) as uow:
            await uow.documents.put(
                org_scope, SEAT_COLLECTION, str(seat.seat_id), seat_to_body(state),
                label=OWNER_LABEL, expected_version=expected,
            )
            uow.events.append("organization.SeatUpserted", ev, label=OWNER_LABEL)
        return seat

    async def handover_seat(
        self,
        org_scope: Scope,
        seat_id: SeatId,
        *,
        holder_kind: SeatHolderKind,
        member_binding_id: BindingId | None,
        artisan_id: str | None,
    ) -> Seat:
        """给席位换负责方；过往交办历史、制度归属与组织记忆全留在组织玄圃。"""
        await self._require_org(org_scope)
        found = await self._docs.get_seat(org_scope, seat_id)
        if found is None:
            raise NotFoundError(f"席位 {seat_id} 不存在")
        old_state, ver = found
        moved = apply_handover(
            old_state.seat,
            holder_kind=holder_kind,
            member_binding_id=member_binding_id,
            artisan_id=artisan_id,
        )
        new_state = SeatState(seat=moved, vacant=False, vacant_reason=None)
        ev = SeatHandedOver(seat_id=str(seat_id), name=moved.name,
                            holder_kind=moved.holder_kind).model_dump(mode="json")
        async with self._storage().unit_of_work(org_scope) as uow:
            await uow.documents.put(
                org_scope, SEAT_COLLECTION, str(seat_id), seat_to_body(new_state),
                label=OWNER_LABEL, expected_version=ver,
            )
            uow.events.append("organization.SeatHandedOver", ev, label=OWNER_LABEL)

        # 若有原成员绑定且互联发件箱已接，通知原成员该席位已交接（不含历史私有内容）
        old_binding = old_state.seat.member_binding_id
        outbox = self._outbox()
        if outbox is not None and old_binding is not None and old_binding != member_binding_id:
            in_flight = [
                a for a in await self._docs.list_assignments(org_scope, seat_id=seat_id)
                if a.assignment.state in ("dispatched", "accepted", "reschedule_requested", "draft_ready")
            ]
            if in_flight:
                await outbox.send(
                    org_scope,
                    old_binding,
                    topic="assignment.update",
                    payload={
                        "action": "seat_handed_over",
                        "seat_id": str(seat_id),
                        "assignment_ids": [str(a.assignment.assignment_id) for a in in_flight],
                    },
                    idempotency_key=f"org.handover.stop:{seat_id}:{ver}",
                )
        return moved

    async def active_goals(self, org_scope: Scope) -> list[Goal]:
        """生效中的组织目标，按优先级升序。"""
        await self._require_org(org_scope)
        return sort_active_goals(await self._docs.list_goals(org_scope))

    async def goals_for_member(self, org_scope: Scope, binding_id: BindingId) -> list[Goal]:
        """只返回负责席位当前由该成员坐的生效目标。"""
        await self._require_org(org_scope)
        goals = await self._docs.list_goals(org_scope)
        seats = [s.seat for s in await self._docs.list_seats(org_scope) if not s.vacant]
        return filter_goals_for_member(goals, seats, binding_id)

    async def set_goal(self, org_scope: Scope, goal: Goal) -> Goal:
        """新建或修改一条组织目标；生效已满上限（默认 5 条）再新增抛 ``QuotaExceededError``。"""
        await self._require_org(org_scope)
        validate_goal(goal, max_active=self._max_active_goals)
        if await self._docs.get_seat(org_scope, goal.responsible_seat_id) is None:
            raise NotFoundError(f"负责席位 {goal.responsible_seat_id} 不存在")
        existing_list = await self._docs.list_goals(org_scope)
        existing_map = {str(g.goal_id): g for g in existing_list}
        check_active_goal_quota(existing_map, goal, max_active=self._max_active_goals)
        found = await self._docs.get_goal(org_scope, goal.goal_id)
        expected = None if found is None else found[1]
        ev = GoalSet(goal_id=str(goal.goal_id), title=goal.title,
                     priority=goal.priority).model_dump(mode="json")
        async with self._storage().unit_of_work(org_scope) as uow:
            await uow.documents.put(
                org_scope, GOAL_COLLECTION, str(goal.goal_id), goal_to_body(goal),
                label=OWNER_LABEL, expected_version=expected,
            )
            uow.events.append("organization.GoalSet", ev, label=OWNER_LABEL)
        return goal

    async def retire_goal(self, org_scope: Scope, goal_id: GoalId) -> Goal:
        """停用一条组织目标；不存在抛 ``NotFoundError``。"""
        await self._require_org(org_scope)
        found = await self._docs.get_goal(org_scope, goal_id)
        if found is None:
            raise NotFoundError(f"目标 {goal_id} 不存在")
        goal, ver = found
        retired = replace(goal, state="retired")
        ev = GoalRetired(goal_id=str(goal_id), title=retired.title,
                         priority=retired.priority).model_dump(mode="json")
        async with self._storage().unit_of_work(org_scope) as uow:
            await uow.documents.put(
                org_scope, GOAL_COLLECTION, str(goal_id), goal_to_body(retired),
                label=OWNER_LABEL, expected_version=ver,
            )
            uow.events.append("organization.GoalRetired", ev, label=OWNER_LABEL)
        return retired

    async def dispatch_to_seat(
        self,
        org_scope: Scope,
        *,
        seat_id: SeatId,
        brief: str,
        commission_id: str | None,
        due_at: datetime | None,
    ) -> Assignment:
        """派一件交办到席位；不存在抛 ``NotFoundError``。"""
        await self._require_org(org_scope)
        found = await self._docs.get_seat(org_scope, seat_id)
        if found is None:
            raise NotFoundError(f"席位 {seat_id} 不存在")
        return await self._assignments.dispatch(
            org_scope, found[0], brief=brief, commission_id=commission_id, due_at=due_at,
        )

    async def assignments(self, org_scope: Scope, *,
                          seat_id: SeatId | None = None) -> list[Assignment]:
        """交办列表（可按席位筛），按派出先后。"""
        await self._require_org(org_scope)
        return [r.assignment for r in await self._docs.list_assignments(org_scope, seat_id=seat_id)]

    async def assignment_records(self, org_scope: Scope, *,
                                 seat_id: SeatId | None = None) -> list[AssignmentRecord]:
        """交办完整记录（含待验收、挂起与升级原因），按派出先后。"""
        await self._require_org(org_scope)
        return await self._docs.list_assignments(org_scope, seat_id=seat_id)

    # ---- 交办推进与匠人坐席验收（加法能力，见 O2 设计稿第 8 节） ----

    async def record_member_update(
        self,
        org_scope: Scope,
        assignment_id: AssignmentId,
        *,
        state: MemberUpdateState,
        proposed_due_at: datetime | None = None,
        note: str = "",
    ) -> Assignment:
        """记录成员经互联发回的接单、推辞或商量改期回执。"""
        await self._require_org(org_scope)
        return await self._assignments.record_member_update(
            org_scope, assignment_id, state=state, proposed_due_at=proposed_due_at, note=note,
        )

    async def record_member_delivery(
        self,
        org_scope: Scope,
        assignment_id: AssignmentId,
        *,
        outcome_summary: str,
        artifact_ids: tuple[str, ...] = (),
    ) -> Assignment:
        """记录成员交付成果并结案。"""
        await self._require_org(org_scope)
        return await self._assignments.record_member_delivery(
            org_scope, assignment_id, outcome_summary=outcome_summary, artifact_ids=artifact_ids,
        )

    async def submit_artisan_draft(
        self,
        org_scope: Scope,
        assignment_id: AssignmentId,
        *,
        summary: str,
        rationale: str,
        artifact_ids: tuple[str, ...] = (),
        labels: tuple[Label, ...] = (OWNER_LABEL,),
    ) -> tuple[Assignment, AcceptanceResult]:
        """``assisted`` 席位匠人提交初稿：过初验后转 ``draft_ready`` 并经互联发给复核成员。"""
        await self._require_org(org_scope)
        return await self._assignments.submit_artisan_draft(
            org_scope, assignment_id, summary=summary, rationale=rationale,
            artifact_ids=artifact_ids, labels=labels,
        )

    async def submit_artisan_outcome(
        self,
        org_scope: Scope,
        assignment_id: AssignmentId,
        *,
        action_category: str,
        decision: ArtisanDecision,
        summary: str,
        rationale: str,
        artifact_ids: tuple[str, ...] = (),
        amount: float | None = None,
        labels: tuple[Label, ...] = (OWNER_LABEL,),
    ) -> tuple[Assignment, AcceptanceResult]:
        """匠人坐席（含审批席位）提交结果，必须经 ``SeatAcceptance`` 代码验收通过才可 ``completed``。"""
        await self._require_org(org_scope)
        return await self._assignments.submit_artisan_outcome(
            org_scope, assignment_id, action_category=action_category, decision=decision,
            summary=summary, rationale=rationale, artifact_ids=artifact_ids,
            amount=amount, labels=labels,
        )

    async def resolve_escalated_assignment(
        self,
        org_scope: Scope,
        assignment_id: AssignmentId,
        *,
        approved: bool,
        summary: str = "",
    ) -> Assignment:
        """组织唯一管理员亲手拍板被升级的 ``pending_acceptance`` 交办。"""
        await self._require_org(org_scope)
        self._require_admin_actor(org_scope)
        return await self._assignments.resolve_escalated(
            org_scope, assignment_id, approved=approved, summary=summary,
        )

    # ---- 制度、审批与外部事件订阅 ----

    async def upsert_rule(self, org_scope: Scope, rule: OrgRule) -> OrgRule:
        """新建或更新一条组织制度。"""
        await self._require_org(org_scope)
        validate_rule(rule)
        if rule.approver_seat_id is not None:
            seat_found = await self._docs.get_seat(org_scope, rule.approver_seat_id)
            if seat_found is None:
                raise NotFoundError(f"审批席位 {rule.approver_seat_id} 不存在")
            if not seat_found[0].seat.is_approver:
                raise InvalidRequestError(f"席位 {rule.approver_seat_id} 未标记为审批席位")
        existing = await self._storage().documents.get(org_scope, RULE_COLLECTION, rule.rule_id)
        expected = None if existing is None else existing.version
        async with self._storage().unit_of_work(org_scope) as uow:
            await uow.documents.put(
                org_scope, RULE_COLLECTION, rule.rule_id, rule_to_body(rule),
                label=OWNER_LABEL, expected_version=expected,
            )
        return rule

    async def list_rules(self, org_scope: Scope) -> list[OrgRule]:
        """全部组织制度，按动作类别排序。"""
        await self._require_org(org_scope)
        return sorted(await self._docs.list_rules(org_scope),
                      key=lambda r: (r.action_category, r.rule_id))

    async def subscribe_event(self, org_scope: Scope, sub: EventSubscription) -> EventSubscription:
        """管理员显式开启或更新一条外部系统事件订阅。"""
        await self._require_org(org_scope)
        self._require_admin_actor(org_scope)
        validate_subscription(sub)
        if await self._docs.get_seat(org_scope, sub.target_seat_id) is None:
            raise NotFoundError(f"目标席位 {sub.target_seat_id} 不存在")
        stamped = replace(sub, enabled_by_admin_id=org_scope.actor.id)
        existing = await self._storage().documents.get(
            org_scope, SUBSCRIPTION_COLLECTION, stamped.subscription_id,
        )
        expected = None if existing is None else existing.version
        async with self._storage().unit_of_work(org_scope) as uow:
            await uow.documents.put(
                org_scope, SUBSCRIPTION_COLLECTION, stamped.subscription_id,
                subscription_to_body(stamped), label=OWNER_LABEL, expected_version=expected,
            )
        return stamped

    async def list_subscriptions(self, org_scope: Scope) -> list[EventSubscription]:
        """列全部外部系统事件订阅。"""
        await self._require_org(org_scope)
        return sorted(await self._docs.list_subscriptions(org_scope),
                      key=lambda s: (s.source, s.event_type, s.subscription_id))

    async def route_approval(
        self,
        org_scope: Scope,
        *,
        action_category: str,
        summary: str,
        tainted: bool = False,
        source_connection: str | None = None,
        source_event_id: str | None = None,
    ) -> OrgApprovalRecord:
        """按组织制度路由一件审批；无指定席位或染外部内容一律停在管理员「等我」。"""
        await self._require_org(org_scope)
        return await self._approvals.route(
            org_scope, action_category=action_category, summary=summary, tainted=tainted,
            source_connection=source_connection, source_event_id=source_event_id,
        )

    async def list_approvals(self, org_scope: Scope) -> list[OrgApprovalRecord]:
        """列组织审批记录。"""
        await self._require_org(org_scope)
        return await self._docs.list_approvals(org_scope)

    async def resolve_approval(self, org_scope: Scope, approval_id: str, *,
                               approved: bool, reason: str = "") -> OrgApprovalRecord:
        """组织唯一管理员亲手拍板一条审批记录。"""
        await self._require_org(org_scope)
        self._require_admin_actor(org_scope)
        return await self._approvals.resolve_by_admin(
            org_scope, approval_id, approved=approved, reason=reason,
        )

    async def handle_external_event(
        self,
        org_scope: Scope,
        *,
        source: str,
        event_type: str,
        event_id: str,
        payload: Mapping[str, Any],
    ) -> list[ExternalTriggerOutcome]:
        """处理外部系统事件：内容只当 ``trust="external"`` 数据，由此引出的审批停管理员「等我」。"""
        await self._require_org(org_scope)
        return await self._external.handle_event(
            org_scope, source=source, event_type=event_type, event_id=event_id, payload=payload,
        )

    async def sync_goals_to_member(self, org_scope: Scope, binding_id: BindingId) -> str | None:
        """将成员所坐席位负责的目标经互联 ``directory.sync`` 同步给该成员。"""
        await self._require_org(org_scope)
        outbox = self._outbox()
        if outbox is None:
            return None
        goals = await self.goals_for_member(org_scope, binding_id)
        payload = {
            "kind": "member_goals",
            "goals": [goal_to_body(g) for g in goals],
        }
        return await outbox.send(
            org_scope,
            binding_id,
            topic="directory.sync",
            payload=payload,
            idempotency_key=f"org.goals.sync:{binding_id}:{','.join(str(g.goal_id) for g in goals)}",
        )

    # ---- 领域事件处理器（订阅 federation.MemberLeft / EnvelopeReceived） ----

    async def on_member_left(self, envelope: EventEnvelope) -> None:
        """事件处理器：收到 ``federation.MemberLeft`` 时标空席位待补人并挂起在途交办。"""
        org_owner = OwnerId(str(envelope.payload["org_owner_id"]))
        if envelope.owner_id != org_owner:
            return
        org_sys = await self._issuer().system(org_owner, actor_id="organization")
        prof = await self._profiles().profile(org_sys)
        if prof.kind != "organization":
            return
        binding_id = BindingId(str(envelope.payload["binding_id"]))
        await self._assignments.handle_member_left(org_sys, binding_id)

    async def on_envelope_received(self, envelope: EventEnvelope) -> None:
        """事件处理器：处理组织收到的 ``assignment.update`` / ``assignment.deliver`` / ``approval.decision``。"""
        topic = str(envelope.payload.get("topic", ""))
        if topic not in ("assignment.update", "assignment.deliver", "approval.decision"):
            return
        org_sys = await self._issuer().system(envelope.owner_id, actor_id="organization")
        prof = await self._profiles().profile(org_sys)
        if prof.kind != "organization":
            return
        envelope_id = str(envelope.payload["envelope_id"])
        doc = await self._storage().documents.get(org_sys, _INBOX_COLLECTION, envelope_id)
        if doc is None:
            return
        body: Mapping[str, Any] = doc.body.get("payload", doc.body)
        binding_id = BindingId(str(envelope.payload["binding_id"]))
        await self._dispatch_inbox_topic(org_sys, topic, binding_id, body)

    async def _dispatch_inbox_topic(
        self,
        org_sys: Scope,
        topic: str,
        binding_id: BindingId,
        body: Mapping[str, Any],
    ) -> None:
        """按互联信封主题分派给交办或审批处理器。"""
        if topic == "assignment.update":
            state: Literal["accepted", "declined", "reschedule_requested"] = body["state"]
            raw_due = body.get("proposed_due_at")
            proposed = datetime.fromisoformat(raw_due) if isinstance(raw_due, str) else None
            await self._assignments.record_member_update(
                org_sys,
                AssignmentId(str(body["assignment_id"])),
                state=state,
                proposed_due_at=proposed,
                note=str(body.get("note", "")),
            )
            return
        if topic == "assignment.deliver":
            await self._assignments.record_member_delivery(
                org_sys,
                AssignmentId(str(body["assignment_id"])),
                outcome_summary=str(body["outcome_summary"]),
                artifact_ids=tuple(str(x) for x in body.get("artifact_ids", ())),
            )
            return
        if topic == "approval.decision":
            await self._approvals.record_member_decision(
                org_sys,
                str(body["approval_id"]),
                sender_binding_id=binding_id,
                approved=bool(body["approved"]),
                reason=str(body.get("reason", "")),
            )


__all__ = ["OrganizationService"]
