"""真闸门 ``GovernedGate``：判定表落库、发事件、写留痕；拍板只记，不办事、不重试。

``table="v2"`` 时按 W3-0 契约稿第 3.3 节判定：先验「主人说的」的戳，再按需问预算、长期授权、久不回，
R11 放行时在写判定的同一事务里记授权用到；判定文档与载荷的拼装在 ``gate_v2``。
``settle``、``withdraw`` 记久不回的结论与收回（契约稿第 3.5 节），只记结论，不办事。
"""

from __future__ import annotations

from dataclasses import replace
from typing import TYPE_CHECKING, Literal

from ulid import ULID

from server.contexts.governance import events as _events  # noqa: F401 —— 导入即登记事件类型
from server.contexts.governance.adapters.documents import GovernanceDocuments, label_for
from server.contexts.governance.application import gate_v2
from server.contexts.governance.domain.models import Decision, RecordItem
from server.contexts.governance.domain.summary import check_summary
from server.kernel.errors import ConflictError, PermissionDeniedError
from server.kernel.gate.policy import (
    OC_EFFECTS,
    PolicyContext,
    is_tainted,
    judge,
    needs_budget,
    needs_grant,
    needs_silence,
)
from server.kernel.gate.policy_v3 import will_hit_r14
from server.kernel.gate.ports import (
    DecisionNotFound,
    DecisionNotWaiting,
    EffectClass,
    GateDecision,
    Origin,
    SilenceNotDue,
)
from server.kernel.gate.seal import screen_owner_said, screen_seat_seal

if TYPE_CHECKING:
    from collections.abc import Callable
    from datetime import datetime

    from server.contexts.governance.application import Clock, Provider
    from server.kernel.gate.policy import Verdict
    from server.kernel.gate.ports import (
        GateRequest,
        GrantLookup,
        GrantMatch,
        SilencePlan,
        SilencePlanner,
    )
    from server.kernel.gate.seal import SealKey
    from server.kernel.models.ports import BudgetVerdict, UsageBudget
    from server.kernel.owner.domain import OwnerKind
    from server.kernel.owner.ports import OwnerProfiles
    from server.kernel.scope import Scope
    from server.kernel.storage.ports import Storage, UnitOfWork

Outcome = Literal["done", "failed", "unknown"]
RowKind = Literal["decided", "outcome", "resolved", "settled", "withdrawn"]
type Policy = Callable[[GateRequest, PolicyContext], Verdict]


class GovernedGate:
    """按判定表（第一版 R0–R9，第二版加 R10–R13）判定，并把判定、事件与留痕在同一事务里落库。"""

    def __init__(self, *, storage: Provider[Storage], budget: Provider[UsageBudget],
                 clock: Clock, policy: Policy = judge,
                 grants: Provider[GrantLookup | None] | None = None,
                 silence: Provider[SilencePlanner | None] | None = None,
                 table: Literal["v1", "v2", "v3"] = "v1", seal_key: SealKey | None = None,
                 profiles: Provider[OwnerProfiles | None] | None = None) -> None:
        """注入存储、用量预算、时钟；``policy`` 只在测试里换（第一版判定表不产生 confirm）。

        第二版（``table="v2"``）另可注入长期授权、久不回规划与验戳钥匙；不注入的对应规则永远不命中。
        第三版（``table="v3"``）另可注入 ``profiles``（读 ``OwnerProfile.kind`` 供 R15 区分个人与组织）。
        授权、久不回与资料的取法在判定时才调，交回 ``None``（段开着但还没有实现）与不注入一样。

        Raises:
            ValueError: 第一版表却给了授权、久不回、钥匙或资料；第二版表给了资料；不认识的表。
        """
        if table == "v1":
            if grants is not None or silence is not None or seal_key is not None \
                    or profiles is not None:
                raise ValueError("第一版判定表不收长期授权、久不回规划、验戳钥匙与主人资料")
        elif table == "v2":
            if profiles is not None:
                raise ValueError("第二版判定表不收主人资料")
        elif table != "v3":
            raise ValueError(f"不认识的判定表：{table!r}")
        self._storage = storage
        self._budget = budget
        self._clock = clock
        self._policy = policy
        self._grants = grants
        self._silence = silence
        self._table: Literal["v1", "v2", "v3"] = table
        self._seal_key = seal_key
        self._profiles = profiles
        self._docs = GovernanceDocuments()

    async def decide(self, request: GateRequest) -> GateDecision:
        """判定一次动作；一个事务里写判定、GateDecided 事件与一行留痕。"""
        if self._table in ("v2", "v3"):
            return await self._decide_v2(request)
        check_summary(request.summary)
        storage, scope = self._storage(), request.scope
        key = request.idempotency_key
        pending = key is not None and await self._docs.has_unknown(
            storage.documents, scope, key)
        admission: BudgetVerdict | None = None
        if needs_budget(request, pending_unknown=pending):
            assert request.purpose is not None  # needs_budget 已保证有用途
            admission = await self._budget().admit(scope, request.purpose)
        verdict = self._policy(request, PolicyContext(pending, admission))
        tainted = is_tainted(request.input_labels)
        now = self._clock()
        decision = Decision(
            id=f"dec_{ULID()}", effect=str(request.effect), action=request.action,
            target=request.target, origin=request.origin, tainted=tainted,
            summary=request.summary, verdict=verdict.verdict, rule=verdict.rule,
            reason=verdict.reason, created_at=now, idempotency_key=key, commission_id=None)
        async with storage.unit_of_work(scope) as uow:
            await self._docs.put_decision(uow, scope, decision, expected_version=None)
            uow.events.append("governance.GateDecided", {
                "decision_id": decision.id, "effect": decision.effect,
                "action": decision.action, "target": decision.target,
                "verdict": decision.verdict, "rule": decision.rule,
                "summary": decision.summary, "tainted": tainted,
                "origin": str(request.origin.value), "change": request.change},
                label=label_for(scope))
            if decision.verdict == "deny":
                self._append_denied(uow, scope, decision)
            await self._append_row(uow, scope, "decided", decision)
        return GateDecision(verdict.verdict, verdict.reason, decision.id)

    async def _decide_v2(self, request: GateRequest) -> GateDecision:
        """第二、三版判定（契约稿第 3.3 节 / W4-0 第 4.2 节）；授权、久不回端口的异常照常外抛，不落判定。"""
        is_v3 = self._table == "v3"
        # 第 0 步：验戳；之后一律用交回的请求。两枚戳验完即清掉，不进任何端口、文档、事件与留痕
        screened, vouched = screen_owner_said(request, self._seal_key, allow_org_admin=is_v3)
        if is_v3:
            screened, seat_vouched = screen_seat_seal(screened, self._seal_key)
        else:
            seat_vouched = False
            if screened.seat_seal is not None:
                screened = replace(screened, seat_seal=None)
        screened = replace(screened, owner_seal=None)
        check_summary(screened.summary)
        storage, scope = self._storage(), screened.scope
        key = screened.idempotency_key
        pending = key is not None and await self._docs.has_unknown(
            storage.documents, scope, key)
        now = self._clock()
        ctx, grant = await self._context(screened, pending, vouched, seat_vouched, now)
        verdict = self._policy(screened, ctx)
        decision_id = f"dec_{ULID()}"
        async with storage.unit_of_work(scope) as uow:
            if verdict.rule == "R11" and grant is not None and not await self._mark_used(
                    uow, screened, grant, decision_id, now):
                # 授权在判定与落库之间不再适用：不带授权、不带久不回重判，交给主人定（必落 R12）
                verdict = self._policy(screened, replace(ctx, grant=None, silence=None))
            decision = gate_v2.decision_from(screened, verdict, id=decision_id, now=now)
            await self._write_v2(uow, screened, decision)
        return GateDecision(verdict.verdict, verdict.reason, decision.id, verdict.basis,
                            verdict.grant_id, verdict.wait_until)

    async def _owner_kind(self, request: GateRequest) -> OwnerKind:
        """第三版 R15 取主人类型；未注入资料端口时按个人（失败即拒）。"""
        if self._table != "v3" or request.effect != EffectClass.APPROVAL:
            return "person"
        profiles = self._profiles() if self._profiles is not None else None
        if profiles is None:
            return "person"
        return (await profiles.profile(request.scope)).kind

    async def _context(self, request: GateRequest, pending: bool, vouched: bool,
                       seat_vouched: bool, now: datetime) -> tuple[PolicyContext, GrantMatch | None]:
        """按需问预算、长期授权、久不回规划与主人类型，拼 ``PolicyContext``；交回它与授权命中。"""
        is_v3 = self._table == "v3"
        owner_kind = await self._owner_kind(request)
        # 第三版下命中 R14 跨隔间时直接停在 R14，不再问预算、长期授权与久不回
        if is_v3 and not pending and will_hit_r14(request):
            ctx = PolicyContext(pending, None, table="v3", vouched=vouched,
                                owner_kind=owner_kind, seat_vouched=seat_vouched)
            return ctx, None
        admission: BudgetVerdict | None = None
        if needs_budget(request, pending_unknown=pending):
            assert request.purpose is not None  # needs_budget 已保证有用途
            admission = await self._budget().admit(request.scope, request.purpose)
        grant: GrantMatch | None = None
        lookup = self._grants() if self._grants is not None else None
        if lookup is not None and needs_grant(request, pending_unknown=pending,
                                              allow_org_admin=is_v3):
            grant = await lookup.match(request, now=now)
        plan: SilencePlan | None = None
        planner = self._silence() if self._silence is not None else None
        if planner is not None and needs_silence(request, pending_unknown=pending, grant=grant,
                                                 allow_org_admin=is_v3):
            plan = await planner.plan(request, now=now)
        ctx = PolicyContext(pending, admission, grant=grant, silence=plan, table=self._table,
                            vouched=vouched, owner_kind=owner_kind, seat_vouched=seat_vouched)
        return ctx, grant

    async def _mark_used(self, uow: UnitOfWork, request: GateRequest, grant: GrantMatch,
                         decision_id: str, now: datetime) -> bool:
        """在写判定的事务里记授权用到；交回假表示授权已不再适用。"""
        lookup = self._grants() if self._grants is not None else None
        if lookup is None:
            raise RuntimeError("授权命中了却取不到 GrantLookup：组合根在判定途中丢了端口")
        return await lookup.mark_used(
            uow, request.scope, grant, decision_id=decision_id, action=request.action,
            counterparty_ids=gate_v2.counterparty_ids(request), now=now)

    async def _write_v2(self, uow: UnitOfWork, request: GateRequest,
                        decision: Decision) -> None:
        """写第二版判定文档、GateDecided、（拒绝时）GateDenied、（确认时）DecisionRequested、
        （按授权放行时）GrantUsed 与一行留痕。"""
        scope = request.scope
        label = label_for(scope)
        await self._docs.put_decision(uow, scope, decision, expected_version=None)
        uow.events.append("governance.GateDecided",
                          gate_v2.decided_payload(decision, request), label=label)
        if decision.verdict == "deny":
            self._append_denied(uow, scope, decision)
        if decision.verdict == "confirm":
            uow.events.append("governance.DecisionRequested",
                              gate_v2.requested_payload(decision), label=label)
            if self._table == "v3" and decision.rule == "R14":
                uow.events.append("governance.CrossCompartmentRequested",
                                  gate_v2.cross_compartment_payload(decision, request),
                                  label=label)
        if decision.basis == "grant":
            uow.events.append("governance.GrantUsed", gate_v2.grant_used_payload(decision),
                              label=label)
        await self._append_row(uow, scope, "decided", decision)

    @staticmethod
    def _append_denied(uow: UnitOfWork, scope: Scope, decision: Decision) -> None:
        """追加 ``GateDenied``（与 ``GateDecided`` 同一事务）。"""
        uow.events.append("governance.GateDenied", {
            "decision_id": decision.id, "rule": decision.rule,
            "reason": decision.reason, "effect": decision.effect,
            "action": decision.action, "origin": str(decision.origin.value)},
            label=label_for(scope))

    async def record(self, scope: Scope, decision_id: str, *, outcome: Outcome,
                     receipt_ref: str | None) -> None:
        """记下放行之后动作的结果；重复同样的结果是空操作，不同的冲突。

        已记 ``unknown`` 后再记 ``unknown`` 先于「放行了没有」判空操作：记 ``unknown`` 会清掉拍板
        （``allows_effect`` 变假），重启恢复对「判定已记、暂存还没终了」的会再记一次。
        """
        storage = self._storage()
        decision, version = await self._load(scope, decision_id)
        if decision.outcome == "unknown" and outcome == "unknown":
            return
        if not decision.allows_effect:
            raise ValueError(f"判定 {decision_id} 没放行，不能记结果")
        if decision.outcome is not None:
            if (decision.outcome, decision.receipt_ref) == (outcome, receipt_ref):
                return
            raise ConflictError(f"判定 {decision_id} 已记过结果 {decision.outcome}，不能改成 {outcome}")
        unknown = outcome == "unknown"
        updated = replace(decision, outcome=outcome, receipt_ref=receipt_ref)
        if unknown:
            # 结果不明另起一轮等待：批准过的 confirm 也要清掉旧拍板，否则不进「等我」、拦不住重试；
            # 旧的批准仍留在 DecisionMade 事件与它的留痕行里
            updated = replace(updated, waiting="unknown_outcome", resolution=None,
                              resolved_at=None)
        label = label_for(scope)
        async with storage.unit_of_work(scope) as uow:
            await self._docs.put_decision(uow, scope, updated, expected_version=version)
            uow.events.append("governance.EffectRecorded", {
                "decision_id": decision_id, "outcome": outcome,
                "receipt_ref": receipt_ref}, label=label)
            if unknown:
                uow.events.append("governance.DecisionRequested", {
                    "decision_id": decision_id, "kind": "unknown_outcome",
                    "summary": decision.summary}, label=label)
            await self._append_row(uow, scope, "outcome", updated)

    async def resolve(self, scope: Scope, decision_id: str, *, approved: bool) -> None:
        """主人对停在门前的事拍板：只记结论，不执行、不重试；只有主人本人（第三版含组织管理员）能拍板。"""
        if not _is_owner(scope, allow_org_admin=self._table == "v3"):
            raise PermissionDeniedError("只有主人本人能拍板")
        storage = self._storage()
        decision, version = await self._load(scope, decision_id)
        resolution: Literal["approved", "rejected"] = "approved" if approved else "rejected"
        if decision.resolution is not None:
            if decision.resolution == resolution:
                return
            raise ConflictError(f"判定 {decision_id} 已拍过板：{decision.resolution}")
        if decision.waiting == "none":
            raise ConflictError(f"判定 {decision_id} 没有在等主人定")
        updated = replace(decision, resolution=resolution, resolved_at=self._clock())
        payload: dict[str, object] = {"decision_id": decision_id, "resolution": resolution}
        if self._table in ("v2", "v3"):
            # 第二、三版：主人确认过的话用主人的名义发；载荷带暂存号与动作，门后执行据此领取或作废
            # 结果不明那一轮的批准只是「看过了」，保留原依据（久不回办的仍是 silence_rule）
            if approved and decision.waiting == "confirm":
                updated = replace(updated, basis="owner_said")
            payload |= {"deferral_ref": decision.deferral_ref, "action": decision.action}
        async with storage.unit_of_work(scope) as uow:
            await self._docs.put_decision(uow, scope, updated, expected_version=version)
            uow.events.append("governance.DecisionMade", payload, label=label_for(scope))
            await self._append_row(uow, scope, "resolved", updated)

    async def settle(self, scope: Scope, decision_id: str, *, act: bool, reason: str) -> None:
        """久不回到点后管家的结论（契约稿第 3.5 节）：同一事务记结论、``SilenceSettled`` 与留痕。

        检查顺序：执行者不是管家（含主人本人，开工前收口 C28）→ ``PermissionDeniedError``；判定不存在 → ``DecisionNotFound``；
        同样的结论 → 空操作；不在等主人定 → ``DecisionNotWaiting``；不许久不回自己办 →
        ``SilenceNotDue``；最后 ``check_summary(reason)``。
        """
        if scope.actor.kind != "butler":
            raise PermissionDeniedError("久不回的结论只由管家记；主人拍板走 resolve")
        decision, version = await self._load(scope, decision_id)
        now = self._clock()
        if _check_settle(decision, act, now):
            return
        check_summary(reason)
        updated = replace(decision, resolution="silence_act" if act else "silence_skip",
                          resolved_at=now, settle_reason=reason,
                          basis="silence_rule" if act else decision.basis)
        async with self._storage().unit_of_work(scope) as uow:
            await self._docs.put_decision(uow, scope, updated, expected_version=version)
            uow.events.append("governance.SilenceSettled", {
                "decision_id": decision_id, "act": act, "reason": reason,
                "deferral_ref": decision.deferral_ref}, label=label_for(scope))
            await self._append_row(uow, scope, "settled", updated)

    async def withdraw(self, scope: Scope, decision_id: str, *, reason: str) -> None:
        """收回一件还在等主人确认的事（契约稿第 3.5 节）：同一事务记 ``withdrawn``、事件与留痕。

        只收 ``confirm`` 且在等确认、还没结论的；结果不明那一轮不收（收了 ``has_unknown`` 就查不到，
        R0 解除，同一请求能重发）。执行者不是管家（含主人本人）→ ``PermissionDeniedError``。
        """
        if scope.actor.kind != "butler":
            raise PermissionDeniedError("收回只由管家做；主人不要这件事用 resolve(approved=False)")
        decision, version = await self._load(scope, decision_id)
        if decision.verdict != "confirm" or decision.waiting != "confirm" \
                or decision.resolution is not None:
            raise DecisionNotWaiting(f"判定 {decision_id} 没有在等确认，收不回")
        check_summary(reason)
        updated = replace(decision, resolution="withdrawn", resolved_at=self._clock())
        async with self._storage().unit_of_work(scope) as uow:
            await self._docs.put_decision(uow, scope, updated, expected_version=version)
            uow.events.append("governance.DecisionWithdrawn", {
                "decision_id": decision_id, "reason": reason,
                "deferral_ref": decision.deferral_ref}, label=label_for(scope))
            await self._append_row(uow, scope, "withdrawn", updated)

    async def request_confirmation(self, scope: Scope, decision_id: str) -> None:
        """把 ``confirm`` 判定设成等主人定（第 3 波用）；已在等或已拍板是空操作。"""
        storage = self._storage()
        decision, version = await self._load(scope, decision_id)
        if decision.verdict != "confirm":
            raise ValueError(f"判定 {decision_id} 不是 confirm，不用等主人定")
        if decision.waiting != "none" or decision.resolution is not None:
            return
        updated = replace(decision, waiting="confirm")
        async with storage.unit_of_work(scope) as uow:
            await self._docs.put_decision(uow, scope, updated, expected_version=version)
            uow.events.append("governance.DecisionRequested", {
                "decision_id": decision_id, "kind": "confirm",
                "summary": decision.summary}, label=label_for(scope))

    async def _load(self, scope: Scope, decision_id: str) -> tuple[Decision, int]:
        """读本主人的判定；没有或属于别人抛 ``DecisionNotFound``。"""
        found = await self._docs.decision(self._storage().documents, scope, decision_id)
        if found is None:
            raise DecisionNotFound(f"判定 {decision_id} 不存在")
        return found

    async def _append_row(self, uow: UnitOfWork, scope: Scope,
                          kind: RowKind, d: Decision) -> None:
        """追加一行留痕；只收引用与摘要。"""
        await self._docs.append_record(uow, scope, RecordItem(
            id=f"rec_{ULID()}", at=self._clock(), actor=scope.actor, kind=kind,
            action=d.action, summary=d.summary, effect=d.effect, verdict=d.verdict,
            outcome=d.outcome if kind == "outcome" else None, ref=d.id, undo_id=None,
            target=d.target, origin=str(d.origin.value), decision_id=d.id, basis=d.basis))


def _is_owner(scope: Scope, *, allow_org_admin: bool = False) -> bool:
    """执行者是不是主人本人；第三版还认经签发的组织管理员作用域。"""
    actor = scope.actor
    if actor.kind != "owner":
        return False
    if allow_org_admin:
        return bool(actor.id)
    return actor.id == scope.owner_id


def _check_settle(decision: Decision, act: bool, now: datetime) -> bool:
    """``settle`` 的状态检查（契约稿第 3.5 节）；交回真表示同样的结论已记过、是空操作。

    Raises:
        DecisionNotWaiting: 已拍板、已了结，或不是在等主人定的 ``confirm``（含结果不明转去等主人看）。
        SilenceNotDue: 久不回不能自己办（见 ``_silence_blocked``）。
    """
    resolution = "silence_act" if act else "silence_skip"
    if decision.resolution == resolution:
        return True
    if decision.resolution is not None or decision.verdict != "confirm" \
            or decision.waiting != "confirm":
        raise DecisionNotWaiting(f"判定 {decision.id} 没有在等主人定")
    blocked = _silence_blocked(decision, now)
    if blocked is not None:
        raise SilenceNotDue(f"判定 {decision.id} 不能按久不回办：{blocked}")
    return False


def _silence_blocked(decision: Decision, now: datetime) -> str | None:
    """久不回不能自己办的原因（与 ``SilencePlanner`` 的规则双重把关，A3 不靠一处）；能办交回 None。"""
    checks = (
        (decision.wait_until is None, "没有约定等到几点"),
        (decision.wait_until is not None and now < decision.wait_until, "还没到点"),
        (decision.tainted, "碰过外面读来的内容"),
        (decision.origin == Origin.EXTERNAL_DERIVED, "由外来内容引出"),
        (decision.answers is not None, "是在回应别人的来函"),
        (decision.effect not in OC_EFFECTS, "不是对外发声或承诺"),
        (decision.rule == "R14", "跨隔间内容必须当次确认"),
    )
    return next((why for hit, why in checks if hit), None)
