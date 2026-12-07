"""假闸门的第二版判定（W3-0 契约稿第 3.2、3.3、11.2 节）与脚本化的授权、久不回、「主人说的」。

``V2Table`` 是 ``TableGate(table="v2")`` 的判定部分：判定前先 ``screen_owner_said`` 验戳（R10 不信
调用方，开工前评审 R3），再按 ``policy.needs_budget``、``needs_grant``、``needs_silence`` 决定问不问
预算、授权、久不回，最后调与真闸门同一份 ``policy.judge``，所以真假闸门对同一请求给出同一结果。
R11 放行时在注入的存储（缺省是内部一份 ``MemoryStorage``）的一个 ``unit_of_work`` 里调 ``GrantLookup.mark_used``，交回假就
不带授权、不带久不回重判（必落 R12，不给 ``wait_until``）。

``Gate.settle``、``withdraw`` 的状态规则（契约稿第 3.5 节）在 ``settle_record``、``withdraw_record``，
``TableGate`` 查过执行者与判定号后调它们。本模块不在运行时 import ``tests.fakes.gate``（那边在
文件末尾转出这里的类）。
"""

from __future__ import annotations

from dataclasses import dataclass, replace
from typing import TYPE_CHECKING, Any, Literal

from server.contexts.governance.domain.summary import check_summary
from server.kernel.gate.policy import (
    OC_EFFECTS,
    PolicyContext,
    Verdict,
    is_tainted,
    judge,
    needs_budget,
    needs_grant,
    needs_silence,
)
from server.kernel.gate.policy_v3 import format_compartment, will_hit_r14
from server.kernel.gate.ports import DecisionNotWaiting, EffectClass, Origin, SilenceNotDue
from server.kernel.gate.seal import is_cross_compartment, screen_owner_said, screen_seat_seal
from server.kernel.storage.memory import MemoryStorage

if TYPE_CHECKING:
    from collections.abc import Callable
    from datetime import datetime

    from server.kernel.gate.ports import (
        GateFacts,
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
    from tests.fakes.gate import DecisionRecord


class FakeGrants:
    """脚本化的 ``GrantLookup``：``match`` 交回给定的命中，``mark_used`` 按脚本交回真假。

    Attributes:
        calls: ``match`` 被问到的请求，按先后。
        used: ``mark_used`` 交回真的判定号，按先后。
    """

    def __init__(self, match: GrantMatch | None = None, *, mark_used: bool = True,
                 raise_if_called: bool = False) -> None:
        """记下脚本；``raise_if_called`` 时任何调用都抛 ``AssertionError``（钱、审批等不该问的场合）。"""
        self._match = match
        self._mark_used = mark_used
        self._raise = raise_if_called
        self.calls: list[GateRequest] = []
        self.used: list[str] = []

    def _guard(self) -> None:
        """脚本说不该被问却被问到：测试失败。"""
        if self._raise:
            raise AssertionError("不该问授权")

    async def match(self, request: GateRequest, *, now: datetime) -> GrantMatch | None:
        """记下请求，交回脚本给的命中。"""
        self._guard()
        self.calls.append(request)
        return self._match

    async def mark_used(self, uow: UnitOfWork, scope: Scope, match: GrantMatch, *,
                        decision_id: str, action: str, counterparty_ids: tuple[str, ...],
                        now: datetime) -> bool:
        """按脚本交回真假；真时记下判定号。"""
        self._guard()
        if self._mark_used:
            self.used.append(decision_id)
        return self._mark_used


class FakeSilence:
    """脚本化的 ``SilencePlanner``：交回给定的规划，记下被问的请求（``calls``）。"""

    def __init__(self, plan: SilencePlan | None = None) -> None:
        """记下脚本。"""
        self._plan = plan
        self.calls: list[GateRequest] = []

    async def plan(self, request: GateRequest, *, now: datetime) -> SilencePlan | None:
        """记下请求，交回脚本给的规划。"""
        self.calls.append(request)
        return self._plan


class FakeOwnerWords:
    """脚本化的 ``OwnerWords``：交回给定的真假，或按给定的规则算；记下（消息 id，事实）。"""

    def __init__(self, vouch: bool | Callable[[Scope, str, GateFacts], bool] = True) -> None:
        """记下脚本。"""
        self._vouch = vouch
        self.calls: list[tuple[str, GateFacts]] = []

    async def vouch(self, scope: Scope, evidence_ref: str, facts: GateFacts, *,
                    now: datetime) -> bool:
        """记下调用，交回脚本的结论。"""
        self.calls.append((evidence_ref, facts))
        if isinstance(self._vouch, bool):
            return self._vouch
        return self._vouch(scope, evidence_ref, facts)


@dataclass(frozen=True)
class V2Outcome:
    """第二版的一次判定：验戳之后的请求（戳已清掉，进留痕用）与判定结论。"""

    request: GateRequest
    verdict: Verdict


class V2Table:
    """假闸门的第二版判定：验戳、问预算、问授权、问久不回、``policy.judge``、记授权用到。"""

    def __init__(self, budget: UsageBudget, *, grants: GrantLookup | None,
                 silence: SilencePlanner | None, clock: Callable[[], datetime],
                 seal_key: SealKey | None, grant_used: list[tuple[str, str]],
                 storage: Storage | None = None,
                 table: Literal["v2", "v3"] = "v2",
                 profiles: OwnerProfiles | None = None,
                 cross_compartment: list[tuple[str, dict[str, Any]]] | None = None) -> None:
        """注入预算、授权、久不回、时钟、钥匙，以及假闸门记「用到授权」与「跨隔间请求」的列表。

        ``storage`` 给了就在它上面开记用到的事务（须与授权实现读写的是同一份），不给用内部一份新的。
        """
        self._budget = budget
        self._grants = grants
        self._silence = silence
        self._clock = clock
        self._seal_key = seal_key
        self._grant_used = grant_used
        self._storage: Storage = storage if storage is not None else MemoryStorage(clock=clock)
        """记授权用到时开事务用（与真闸门写判定的事务对应）。"""
        self._table: Literal["v2", "v3"] = table
        self._profiles = profiles
        self._cross_compartment = cross_compartment

    async def _owner_kind(self, request: GateRequest) -> OwnerKind:
        """第三版 R15 取主人类型；未注入资料端口时按个人（失败即拒）。"""
        if self._table != "v3" or request.effect != EffectClass.APPROVAL or self._profiles is None:
            return "person"
        return (await self._profiles.profile(request.scope)).kind

    async def _context(self, request: GateRequest, *, pending_unknown: bool, vouched: bool,
                       seat_vouched: bool,
                       now: datetime) -> tuple[PolicyContext, GrantMatch | None]:
        """按需问预算、授权、久不回与主人类型，拼 ``PolicyContext``。"""
        is_v3 = self._table == "v3"
        owner_kind = await self._owner_kind(request)
        if is_v3 and not pending_unknown and will_hit_r14(request):
            return PolicyContext(pending_unknown, budget=None, table="v3", vouched=vouched,
                                 owner_kind=owner_kind, seat_vouched=seat_vouched), None
        budget: BudgetVerdict | None = None
        if needs_budget(request, pending_unknown=pending_unknown):
            assert request.purpose is not None  # needs_budget 已保证
            budget = await self._budget.admit(request.scope, request.purpose)
        grant = None
        if self._grants is not None and needs_grant(
                request, pending_unknown=pending_unknown, allow_org_admin=is_v3):
            grant = await self._grants.match(request, now=now)
        plan = None
        if self._silence is not None and needs_silence(
                request, pending_unknown=pending_unknown, grant=grant, allow_org_admin=is_v3):
            plan = await self._silence.plan(request, now=now)
        ctx = PolicyContext(pending_unknown, budget=budget, grant=grant, silence=plan,
                            table=self._table, vouched=vouched, owner_kind=owner_kind,
                            seat_vouched=seat_vouched)
        return ctx, grant

    async def decide(self, request: GateRequest, *, pending_unknown: bool,
                     decision_id: str) -> V2Outcome:
        """按第二、三版顺序判定；授权、久不回抛的异常照常往外抛。"""
        is_v3 = self._table == "v3"
        screened, vouched = screen_owner_said(request, self._seal_key, allow_org_admin=is_v3)
        if is_v3:
            screened, seat_vouched = screen_seat_seal(screened, self._seal_key)
        else:
            seat_vouched = False
            if screened.seat_seal is not None:
                screened = replace(screened, seat_seal=None)
        # 戳验完即清掉，与真闸门一样不交给授权、久不回端口，也不进留痕
        screened = replace(screened, owner_seal=None)
        now = self._clock()
        ctx, grant = await self._context(screened, pending_unknown=pending_unknown,
                                         vouched=vouched, seat_vouched=seat_vouched, now=now)
        verdict = judge(screened, ctx)
        if verdict.rule == "R11" and grant is not None:
            if not await self._mark_used(screened, grant, decision_id, now):
                # 授权在判定与落库之间不再适用：不带授权、不带久不回重判，交给主人定
                verdict = judge(screened, replace(ctx, grant=None, silence=None))
        if is_v3 and verdict.rule == "R14" and verdict.verdict == "confirm" \
                and self._cross_compartment is not None:
            _, sources = is_cross_compartment(screened)
            dest = screened.target_compartment or screened.scope.compartment
            self._cross_compartment.append((screened.scope.owner_id, {
                "decision_id": decision_id,
                "from_compartments": [format_compartment(c) for c in sources],
                "to_compartment": format_compartment(dest),
            }))
        return V2Outcome(screened, verdict)

    async def _mark_used(self, request: GateRequest, grant: GrantMatch, decision_id: str,
                         now: datetime) -> bool:
        """在一个事务里记授权用到；成功时在同一事务里记进假闸门的 ``grant_used``。"""
        assert self._grants is not None  # 只在问过授权之后调
        facts = request.facts
        counterparty_ids = tuple(c.contact_id for c in facts.counterparty) if facts else ()
        async with self._storage.unit_of_work(request.scope) as uow:
            used = await self._grants.mark_used(
                uow, request.scope, grant, decision_id=decision_id, action=request.action,
                counterparty_ids=counterparty_ids, now=now)
            if used:
                self._grant_used.append((request.scope.owner_id, decision_id))
        return used


def _silence_blocked(record: DecisionRecord, now: datetime) -> bool:
    """久不回不能自己办：没有或没到 ``wait_until``、染了外来（含被发送东西自带的标签）、
    外来引出、回应来函、不是对外或承诺（与真闸门同一组六种情形）。"""
    request, facts = record.request, record.facts
    tainted = is_tainted(request.input_labels) or (
        facts is not None and is_tainted(facts.carried_labels))
    return (record.wait_until is None or now < record.wait_until or tainted
            or request.origin == Origin.EXTERNAL_DERIVED
            or (facts is not None and facts.answers is not None)
            or request.effect not in OC_EFFECTS
            or record.rule == "R14")


def settle_record(record: DecisionRecord, decision_id: str, *, act: bool, reason: str,
                  clock: Callable[[], datetime] | None) -> None:
    """按契约稿第 3.5 节的顺序给假闸门的一次判定记久不回的结论（执行者与判定号已由调用方查过）。

    Raises:
        DecisionNotWaiting: 已有别的结论，或不是在等确认的 ``confirm``（含结果不明转去等主人看）。
        SilenceNotDue: 久不回不能自己办。
        ValueError: ``reason`` 空、超 200 字或形似凭据。
    """
    resolution = "silence_act" if act else "silence_skip"
    if record.resolution == resolution:
        return
    if record.resolution is not None or record.verdict != "confirm" \
            or record.waiting != "confirm":
        raise DecisionNotWaiting(f"判定 {decision_id} 没有在等主人定")
    assert clock is not None  # 只有第二版表会 confirm，第二版表必有时钟
    if _silence_blocked(record, clock()):
        raise SilenceNotDue(f"判定 {decision_id} 不能按久不回办")
    check_summary(reason)
    record.resolution, record.settle_reason = resolution, reason
    if act:
        record.basis = "silence_rule"


def withdraw_record(record: DecisionRecord, decision_id: str, *, reason: str) -> None:
    """收回假闸门里一件还在等的事（执行者与判定号已由调用方查过）。

    Raises:
        DecisionNotWaiting: 不是还在等确认的 ``confirm``（结果不明那一轮也不收：收回会解除 R0）。
        ValueError: ``reason`` 空、超 200 字或形似凭据。
    """
    if record.verdict != "confirm" or record.waiting != "confirm" \
            or record.resolution is not None:
        raise DecisionNotWaiting(f"判定 {decision_id} 没有在等，收不回")
    check_summary(reason)
    record.resolution = "withdrawn"


__all__ = ["FakeGrants", "FakeOwnerWords", "FakeSilence", "V2Outcome", "V2Table",
           "settle_record", "withdraw_record"]
