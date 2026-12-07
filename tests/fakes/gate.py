"""闸门与撤回的假实现（规范第 7.1 节）：按判定表 R0–R9 判定的 ``TableGate``，与 ``FakeUndo``。

``TableGate`` 是判定表的参考实现：按 R0 到 R9 的顺序取第一条命中的。R0 需要状态——每位主人
记下「结果不明」的 ``idempotency_key``，直到主人对那次判定拍板（``resolve``）。

``TableGate(table="v2")`` 开第二版判定表（W3-0 契约稿第 3.2 节）：判定交给 ``tests.fakes.gate_v2``
的 ``V2Table``，与真闸门调同一份 ``policy.judge``；脚本化的 ``FakeGrants``、``FakeSilence``、
``FakeOwnerWords`` 也在那个文件，本文件末尾转出。
"""

from __future__ import annotations

from dataclasses import dataclass
from datetime import datetime, timedelta
from itertools import count
from typing import TYPE_CHECKING, Any, Literal

from ulid import ULID

from server.kernel.errors import ConflictError, PermissionDeniedError
from server.kernel.gate.ports import (
    Basis,
    DecisionNotFound,
    EffectClass,
    GateDecision,
    Origin,
    UndoExpired,
    UndoHandle,
    UndoNotFound,
)

# 第二版的判定与脚本化端口在 gate_v2.py（本文件加了会超 500 行）；后三个在这里转出，调用方照旧从本模块取
from tests.fakes.gate_v2 import FakeGrants as FakeGrants
from tests.fakes.gate_v2 import FakeOwnerWords as FakeOwnerWords
from tests.fakes.gate_v2 import FakeSilence as FakeSilence
from tests.fakes.gate_v2 import V2Table, settle_record, withdraw_record

if TYPE_CHECKING:
    from collections.abc import Callable, Mapping

    from server.kernel.commands import CommandBus, CommandResult
    from server.kernel.gate.ports import (
        GateFacts,
        GateRequest,
        GrantLookup,
        SilencePlanner,
    )
    from server.kernel.gate.seal import SealKey
    from server.kernel.models.ports import UsageBudget
    from server.kernel.owner.ports import OwnerProfiles
    from server.kernel.scope import Scope
    from server.kernel.storage.ports import Storage
    from tests.fakes.scheduler import FakeClock

Verdict = Literal["allow", "confirm", "deny"]
Outcome = Literal["done", "failed", "unknown"]

R0_REASON = "上一次结果还不清楚，等你看过再办"
R1_REASON = "外面读来的内容不能改动已有的东西、魂、授权和设置"
R2_REASON = "外来内容不能引出对外动作"
R5_REASON = "第一版不替你对外发送：邀请已拟好，请你自己发"
R6_REASON = "动钱、审批、承诺都要你自己来，管家不代办"
R7_NO_PURPOSE = "调模型或搜索没说用途（purpose），闸门无法问预算：这是调用方的错"
R9_REASON = "闸门不认识这类动作"

_HOLD_BY_OWNER = frozenset({EffectClass.MONEY, EffectClass.APPROVAL, EffectClass.COMMITMENT})
_METERED = frozenset({EffectClass.MODEL_CALL, EffectClass.SEARCH})
_EXTERNAL_OK = frozenset({EffectClass.OWNER_DOMAIN, EffectClass.READ_EXTERNAL})


@dataclass
class DecisionRecord:
    """一次判定的留痕。"""

    owner_id: str
    request: GateRequest
    verdict: Verdict
    rule: str
    outcome: Outcome | None = None
    receipt_ref: str | None = None
    approved: bool | None = None
    basis: Basis | None = None
    grant_id: str | None = None
    wait_until: datetime | None = None
    resolution: str | None = None
    """主人、久不回或收回的结论：``approved``、``rejected``、``silence_act``、``silence_skip``、
    ``withdrawn``；没有为 None。"""
    facts: GateFacts | None = None
    settle_reason: str | None = None
    waiting: Literal["none", "confirm", "unknown_outcome"] = "none"
    """与真闸门判定文档的 ``waiting`` 同义：等主人确认、结果不明等主人看，或不在等。"""


def _has_external(request: GateRequest) -> bool:
    """这次动作是否用到了外部内容。"""
    return any(label.trust == "external" for label in request.input_labels)


def _static_rule(request: GateRequest) -> tuple[str, Verdict, str] | None:
    """R1–R6、R8：不需要问别人的规则；R7、R9 返回 None 交给调用方。"""
    effect = request.effect
    if _has_external(request) and (request.change in ("modify", "delete") or request.touches):
        return "R1", "deny", R1_REASON
    if request.origin == Origin.EXTERNAL_DERIVED and effect not in _EXTERNAL_OK:
        return "R2", "deny", R2_REASON
    if effect == EffectClass.OWNER_DOMAIN:
        reason = "外来内容新建的记录标为待核实" if _has_external(request) else "主人自己的地盘"
        return "R3", "allow", reason
    if effect == EffectClass.OUTWARD:
        if request.target == "self":
            return "R4", "allow", "只发给你自己"
        return "R5", "deny", R5_REASON
    if effect in _HOLD_BY_OWNER:
        return "R6", "deny", R6_REASON
    if effect == EffectClass.READ_EXTERNAL:
        return "R8", "allow", "读来的结果标为外部内容"
    return None


class TableGate:
    """按规范第 7.1 节判定表判定的闸门；第一版没有 ``confirm``，``table="v2"`` 开第二版表。"""

    def __init__(self, budget: UsageBudget, *, grants: GrantLookup | None = None,
                 silence: SilencePlanner | None = None, table: Literal["v1", "v2", "v3"] = "v1",
                 clock: Callable[[], datetime] | None = None,
                 seal_key: SealKey | None = None, storage: Storage | None = None,
                 profiles: OwnerProfiles | None = None) -> None:
        """注入用量预算（R7 问它）；第二版另注入授权、久不回、时钟与验戳钥匙；第三版可注入主人资料。

        ``storage`` 是第二、三版 R11 记授权用到时开事务的存储：组合时给授权所在的同一份
        （``FakeGrantsApi.mark_used`` 读写事务里的 ``uow.documents``）；不给时用内部一份新的。

        Raises:
            ValueError: 第一版表却给了授权、久不回、钥匙、存储或资料；第二版表给了资料；
                第二、三版表没给时钟；不认识的表。
        """
        self._budget = budget
        self._ids = count(1)
        self.decisions: dict[str, DecisionRecord] = {}
        self._unclear: dict[tuple[str, str], str] = {}
        """（主人，idempotency_key）→ 结果不明的那次判定号；主人拍板后清掉。"""
        self.requests: list[GateRequest] = []
        """收到的请求（原样，含戳），按先后。"""
        self.grant_used: list[tuple[str, str]] = []
        """（主人，判定号）：R11 放行时与记授权用到同一事务记下。"""
        self.cross_compartment_requested: list[tuple[str, dict[str, Any]]] = []
        """（主人，载荷）：第三版 R14 跨隔间 confirm 时记下（对应 ``CrossCompartmentRequested``）。"""
        self._v2: V2Table | None = None
        self._table: Literal["v1", "v2", "v3"] = table
        self._clock = clock
        if table == "v1":
            if grants is not None or silence is not None or seal_key is not None \
                    or storage is not None or profiles is not None:
                raise ValueError("第一版判定表不收长期授权、久不回规划、验戳钥匙、存储与主人资料")
        elif table in ("v2", "v3"):
            if table == "v2" and profiles is not None:
                raise ValueError("第二版判定表不收主人资料")
            if clock is None:
                raise ValueError("第二、三版判定表要注入时钟")
            self._v2 = V2Table(
                budget, grants=grants, silence=silence, clock=clock,
                seal_key=seal_key, grant_used=self.grant_used, storage=storage,
                table=table, profiles=profiles,
                cross_compartment=self.cross_compartment_requested)
        else:
            raise ValueError(f"不认识的判定表：{table!r}")

    async def decide(self, request: GateRequest) -> GateDecision:
        """按开着的判定表取第一条命中的，留痕后返回。"""
        self.requests.append(request)
        decision_id = f"dec_{next(self._ids)}_{ULID()}"
        owner_id = request.scope.owner_id
        if self._v2 is not None:
            out = await self._v2.decide(request, pending_unknown=self._pending(request),
                                        decision_id=decision_id)
            v = out.verdict
            self.decisions[decision_id] = DecisionRecord(
                owner_id, out.request, v.verdict, v.rule, basis=v.basis, grant_id=v.grant_id,
                wait_until=v.wait_until, facts=out.request.facts,
                waiting="confirm" if v.verdict == "confirm" else "none")
            return GateDecision(v.verdict, v.reason, decision_id, v.basis, v.grant_id,
                                v.wait_until)
        rule, verdict, reason = await self._judge(request)
        self.decisions[decision_id] = DecisionRecord(owner_id, request, verdict, rule)
        return GateDecision(verdict, reason, decision_id)

    def _pending(self, request: GateRequest) -> bool:
        """R0：这位主人同一 key 上一次结果不明、还没拍板。"""
        key = request.idempotency_key
        return key is not None and (request.scope.owner_id, key) in self._unclear

    async def _judge(self, request: GateRequest) -> tuple[str, Verdict, str]:
        """判定：返回（规则，结论，理由）。"""
        if self._pending(request):
            return "R0", "deny", R0_REASON
        static = _static_rule(request)
        if static is not None:
            return static
        if request.effect in _METERED:
            if request.purpose is None:
                return "R7", "deny", R7_NO_PURPOSE
            verdict = await self._budget.admit(request.scope, request.purpose)
            return ("R7", "allow", verdict.reason) if verdict.allowed \
                else ("R7", "deny", verdict.reason)
        return "R9", "deny", R9_REASON

    def _mine(self, scope: Scope, decision_id: str) -> DecisionRecord:
        """取本主人的判定；不存在或属于别人抛 ``DecisionNotFound``。"""
        record = self.decisions.get(decision_id)
        if record is None or record.owner_id != scope.owner_id:
            raise DecisionNotFound(f"判定 {decision_id} 不存在")
        return record

    async def record(self, scope: Scope, decision_id: str, *, outcome: Outcome,
                     receipt_ref: str | None) -> None:
        """记下放行（或主人批准了的 confirm）之后动作的结果；结果不明时按 key 挂起，等主人看。"""
        record = self._mine(scope, decision_id)
        if record.outcome == "unknown" and outcome == "unknown":
            # 与真闸门一致：重复记「结果不明」是空操作，先于「放行了没有」（记 unknown 已清掉拍板）
            return
        approved_confirm = record.verdict == "confirm" and record.resolution in (
            "approved", "silence_act")
        if record.verdict != "allow" and not approved_confirm:
            raise ValueError(f"判定 {decision_id} 没放行，不能记结果")
        record.outcome, record.receipt_ref = outcome, receipt_ref
        if outcome == "unknown":
            # 与真闸门一致：结果不明另起一轮等主人看，清掉旧结论（不再能 settle、withdraw）
            record.waiting, record.resolution = "unknown_outcome", None
        key = record.request.idempotency_key
        if outcome == "unknown" and key is not None:
            self._unclear[(scope.owner_id, key)] = decision_id

    async def resolve(self, scope: Scope, decision_id: str, *, approved: bool) -> None:
        """主人拍板：记下结论，并解除这次判定挂起的 key。

        第二版与真闸门对齐：只有主人本人能拍板；同样的结论是空操作，已有别的结论或不在等抛
        ``ConflictError``；批准等确认的事记依据 ``owner_said``（主人确认过的话用主人的名义发，
        契约稿第 3.3 节），结果不明那一轮的批准保留原依据。第一版表的行为不变（旧测试依赖它）。
        """
        record = self._mine(scope, decision_id)
        if self._v2 is not None and _v2_resolve_is_noop(
                scope, record, decision_id, approved, allow_org_admin=self._table == "v3"):
            return
        if self._v2 is not None and approved and record.waiting == "confirm":
            record.basis = "owner_said"
        record.approved = approved
        record.resolution = "approved" if approved else "rejected"
        key = record.request.idempotency_key
        if key is not None and self._unclear.get((scope.owner_id, key)) == decision_id:
            del self._unclear[(scope.owner_id, key)]

    async def settle(self, scope: Scope, decision_id: str, *, act: bool, reason: str) -> None:
        """久不回到点后管家的结论；规则与真闸门同（契约稿第 3.5 节，见 ``gate_v2.settle_record``）。"""
        _butler_only(scope, "久不回的结论只由管家记；主人拍板走 resolve")
        settle_record(self._mine(scope, decision_id), decision_id, act=act, reason=reason,
                      clock=self._clock)

    async def withdraw(self, scope: Scope, decision_id: str, *, reason: str) -> None:
        """收回一件还在等的事；主人本人不收回（用 ``resolve(approved=False)``）。"""
        _butler_only(scope, "收回只由管家做；主人不要这件事用 resolve(approved=False)")
        withdraw_record(self._mine(scope, decision_id), decision_id, reason=reason)


def _butler_only(scope: Scope, message: str) -> None:
    """执行者不是管家时抛 ``PermissionDeniedError``（开工前收口 C28）。"""
    if scope.actor.kind != "butler":
        raise PermissionDeniedError(message)


def _v2_resolve_is_noop(scope: Scope, record: DecisionRecord, decision_id: str,
                        approved: bool, *, allow_org_admin: bool = False) -> bool:
    """第二、三版 ``resolve`` 的检查，与真闸门同序；交回真表示同样的结论已记过。

    Raises:
        PermissionDeniedError: 拍板的不是主人本人（第三版含经签发的组织管理员）。
        ConflictError: 已有别的结论，或这件事没有在等主人定。
    """
    is_owner = scope.actor.kind == "owner" and (
        bool(scope.actor.id) if allow_org_admin else scope.actor.id == scope.owner_id
    )
    if not is_owner:
        raise PermissionDeniedError("只有主人本人能拍板")
    resolution = "approved" if approved else "rejected"
    if record.resolution is not None:
        if record.resolution == resolution:
            return True
        raise ConflictError(f"判定 {decision_id} 已拍过板：{record.resolution}")
    if record.waiting == "none":
        raise ConflictError(f"判定 {decision_id} 没有在等主人定")
    return False


UNDO_WINDOW = timedelta(days=30)
"""撤回期限（产品目标：30 天）。"""


@dataclass(frozen=True)
class _UndoEntry:
    """一个撤回句柄背后的快照。"""

    owner_id: str
    command: str
    inverse: dict[str, Any]
    summary: str
    expires_at: datetime


class FakeUndo:
    """内存版撤回登记处：撤回时把反向命令交给命令总线执行（照样过闸、留痕）。"""

    def __init__(self, clock: FakeClock, bus: CommandBus) -> None:
        """注入时钟（算过期）与命令总线（执行反向命令）。"""
        self._clock = clock
        self._bus = bus
        self.entries: dict[str, _UndoEntry] = {}

    async def register(self, scope: Scope, *, command: str, inverse: Mapping[str, Any],
                       summary: str) -> UndoHandle:
        """登记反向命令，30 天后过期。"""
        undo_id = f"undo_{ULID()}"
        expires_at = self._clock.now + UNDO_WINDOW
        self.entries[undo_id] = _UndoEntry(scope.owner_id, command, dict(inverse), summary,
                                           expires_at)
        return UndoHandle(undo_id, expires_at)

    def _mine(self, scope: Scope, undo_id: str) -> _UndoEntry:
        """取本主人的句柄；不存在或属于别人抛 ``UndoNotFound``。"""
        entry = self.entries.get(undo_id)
        if entry is None or entry.owner_id != scope.owner_id:
            raise UndoNotFound(f"撤回 {undo_id} 不存在")
        return entry

    async def undo(self, scope: Scope, undo_id: str) -> CommandResult:
        """执行反向命令；成功后句柄用掉，失败则留着可再试。"""
        entry = self._mine(scope, undo_id)
        if self._clock.now >= entry.expires_at:
            raise UndoExpired(f"撤回 {undo_id} 已过期（超过 30 天）")
        result = await self._bus.dispatch(scope, entry.command, entry.inverse)
        if result.ok:
            del self.entries[undo_id]
        return result

    async def discard(self, scope: Scope, undo_id: str) -> bool:
        """丢弃句柄与快照；不存在或属于别人返回 False。"""
        try:
            self._mine(scope, undo_id)
        except UndoNotFound:
            return False
        del self.entries[undo_id]
        return True

