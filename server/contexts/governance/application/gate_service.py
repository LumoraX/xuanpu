"""真闸门 ``GovernedGate``：判定表落库、发事件、写留痕；拍板只记，不办事、不重试。"""

from __future__ import annotations

from dataclasses import replace
from typing import TYPE_CHECKING, Literal

from ulid import ULID

from server.contexts.governance import events as _events  # noqa: F401 —— 导入即登记事件类型
from server.contexts.governance.adapters.documents import GovernanceDocuments, label_for
from server.contexts.governance.domain.models import Decision, RecordItem
from server.contexts.governance.domain.summary import check_summary
from server.kernel.errors import ConflictError, PermissionDeniedError
from server.kernel.gate.policy import PolicyContext, is_tainted, judge, needs_budget
from server.kernel.gate.ports import DecisionNotFound, GateDecision

if TYPE_CHECKING:
    from collections.abc import Callable

    from server.contexts.governance.application import Clock, Provider
    from server.kernel.gate.policy import Verdict
    from server.kernel.gate.ports import GateRequest
    from server.kernel.models.ports import BudgetVerdict, UsageBudget
    from server.kernel.scope import Scope
    from server.kernel.storage.ports import Storage, UnitOfWork

Outcome = Literal["done", "failed", "unknown"]
type Policy = Callable[[GateRequest, PolicyContext], Verdict]


class GovernedGate:
    """按判定表 R0–R9 判定，并把判定、事件与留痕在同一事务里落库。"""

    def __init__(self, *, storage: Provider[Storage], budget: Provider[UsageBudget],
                 clock: Clock, policy: Policy = judge) -> None:
        """注入存储、用量预算、时钟；``policy`` 只在测试里换（第一版判定表不产生 confirm）。"""
        self._storage = storage
        self._budget = budget
        self._clock = clock
        self._policy = policy
        self._docs = GovernanceDocuments()

    async def decide(self, request: GateRequest) -> GateDecision:
        """判定一次动作；一个事务里写判定、GateDecided 事件与一行留痕。"""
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
                uow.events.append("governance.GateDenied", {
                    "decision_id": decision.id, "rule": decision.rule,
                    "reason": decision.reason, "effect": decision.effect,
                    "action": decision.action, "origin": str(request.origin.value)},
                    label=label_for(scope))
            await self._append_row(uow, scope, "decided", decision)
        return GateDecision(verdict.verdict, verdict.reason, decision.id)

    async def record(self, scope: Scope, decision_id: str, *, outcome: Outcome,
                     receipt_ref: str | None) -> None:
        """记下放行之后动作的结果；重复同样的结果是空操作，不同的冲突。"""
        storage = self._storage()
        decision, version = await self._load(scope, decision_id)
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
        """主人对停在门前的事拍板：只记结论，不执行、不重试；只有主人本人能拍板。"""
        actor = scope.actor
        if not (actor.kind == "owner" and actor.id == scope.owner_id):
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
        async with storage.unit_of_work(scope) as uow:
            await self._docs.put_decision(uow, scope, updated, expected_version=version)
            uow.events.append("governance.DecisionMade", {
                "decision_id": decision_id, "resolution": resolution},
                label=label_for(scope))
            await self._append_row(uow, scope, "resolved", updated)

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
                          kind: Literal["decided", "outcome", "resolved"],
                          d: Decision) -> None:
        """追加一行留痕；只收引用与摘要。"""
        await self._docs.append_record(uow, scope, RecordItem(
            id=f"rec_{ULID()}", at=self._clock(), actor=scope.actor, kind=kind,
            action=d.action, summary=d.summary, effect=d.effect, verdict=d.verdict,
            outcome=d.outcome if kind == "outcome" else None, ref=d.id, undo_id=None,
            target=d.target, origin=str(d.origin.value), decision_id=d.id))
