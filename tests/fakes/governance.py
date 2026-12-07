"""治理的假实现：等定的事与留痕由测试放进去，撤回登记在案；长期授权 ``FakeGrantsApi``（第 3 波）。"""

from __future__ import annotations

import base64
import pickle  # noqa: S403 —— 只还原本进程自己存的值对象（同 docbox，仅测试用）
from dataclasses import replace
from datetime import UTC, datetime, time, timedelta
from typing import TYPE_CHECKING, Any
from zoneinfo import ZoneInfo

from ulid import ULID

from server.contexts.governance.api import (
    Grant,
    GrantInvalid,
    GrantNotFound,
    GrantStateConflict,
    GrantUse,
)
from server.contexts.memory.domain.model import SELF_ID
from server.kernel.commands import CommandResult
from server.kernel.errors import ConflictError, NotFoundError, PermissionDeniedError
from server.kernel.gate.policy import is_tainted
from server.kernel.gate.ports import GrantMatch
from server.kernel.scope import Label
from server.kernel.storage.memory import MemoryStorage
from tests.fakes.docbox import DocBox

if TYPE_CHECKING:
    from collections.abc import Callable, Sequence

    from server.contexts.agenda.api import AgendaApi
    from server.contexts.governance.api import (
        CounterpartyRule,
        GrantCondition,
        GrantDraft,
        GrantScope,
        PendingDecision,
        Record,
    )
    from server.contexts.memory.api import MemoryApi
    from server.kernel.gate.ports import GateFacts, GateRequest
    from server.kernel.owner.ports import OwnerProfiles
    from server.kernel.scope import Scope
    from server.kernel.storage.ports import DocumentStore, Storage, UnitOfWork


class FakeGovernance:
    """内存版 ``GovernanceApi``。"""

    def __init__(self, storage: MemoryStorage | None = None) -> None:
        """可共用存储。"""
        storage = storage or MemoryStorage()
        self._decisions = DocBox(storage, "governance_decisions")
        self._records = DocBox(storage, "governance_records")
        self._undone = DocBox(storage, "governance_undone")

    async def add_decision(self, scope: Scope, decision: PendingDecision) -> None:
        """测试用：放进一件等定的事。"""
        await self._decisions.put(scope, decision.decision_id, decision)

    async def add_record(self, scope: Scope, record: Record) -> None:
        """测试用：放进一条留痕；id 重复抛 ConflictError。"""
        if await self._records.get(scope, record.id) is not None:
            raise ConflictError(f"留痕 {record.id} 已存在")
        await self._records.put(scope, record.id, record)

    async def pending_decisions(self, scope: Scope) -> list[PendingDecision]:
        """等主人定的事，按创建时间排。"""
        items: list[PendingDecision] = await self._decisions.all(scope)
        return sorted(items, key=lambda d: d.created_at)

    async def records(self, scope: Scope, *, after: str | None = None,
                      limit: int = 50) -> list[Record]:
        """新的在前（``at``、``id`` 倒序）；``after`` 是上一页最后一条的 id。"""
        items: list[Record] = await self._records.all(scope)
        items.sort(key=lambda r: (r.at, r.id), reverse=True)
        if after is not None:
            ids = [r.id for r in items]
            if after not in ids:
                raise NotFoundError(f"没有留痕 {after}")
            items = items[ids.index(after) + 1:]
        return items[:limit]

    async def undo(self, scope: Scope, undo_id: str) -> CommandResult:
        """撤回，交回 ``ok=True`` 的结果；不认识的 undo_id 抛 NotFoundError，撤过的抛 ConflictError。"""
        items: list[Record] = await self._records.all(scope)
        if all(r.undo_id != undo_id for r in items):
            raise NotFoundError(f"没有可撤回的 {undo_id}")
        if await self._undone.get(scope, undo_id) is not None:
            raise ConflictError(f"{undo_id} 已撤回过")
        await self._undone.put(scope, undo_id, True)
        return CommandResult(ok=True, data={"undo_id": undo_id})

    async def undone(self, scope: Scope) -> set[str]:
        """测试用：已撤回的 undo_id。"""
        return {r.undo_id for r in await self._records.all(scope)
                if r.undo_id and await self._undone.get(scope, r.undo_id)}


# ---- 长期授权（契约稿第 5 节） ----

_GRANTS = "governance.grant"
_USES = "governance.grant_use"
_MAX_DAYS = 365
_SUMMARY_MAX = 120
_GRANTABLE = ("outward", "commitment")
"""能被授权覆盖的效应；钱、审批的请求不去查授权。"""
_SOUND = ("owner_said", "verified")
"""关系断言的出处只认主人说的与已核实的。"""


def _pack(grant: Grant) -> str:
    """授权 → 文本（仅测试用，不是数据格式）。"""
    return base64.b64encode(pickle.dumps(grant)).decode("ascii")


def _unpack(text: str) -> Grant:
    """文本 → 授权。"""
    grant: Grant = pickle.loads(base64.b64decode(text))  # noqa: S301
    return grant


def _effective(grant: Grant, now: datetime) -> Grant:
    """按此刻折算状态：提出或生效的过了 ``until`` 读成 ``expired``。"""
    if grant.state in ("proposed", "active") and now >= grant.scope.until:
        return replace(grant, state="expired")
    return grant


def _owner_only(scope: Scope) -> None:
    """确认、收回、延期只许主人本人。"""
    if scope.actor.kind != "owner":
        raise PermissionDeniedError("长期授权只能由主人本人确认、收回或延期")


def _check_until(until: datetime, now: datetime) -> None:
    """到期时间要晚于现在、不超过现在加 365 天。"""
    if not now < until <= now + timedelta(days=_MAX_DAYS):
        raise GrantInvalid("授权的到期时间要晚于现在、不超过一年")


def _hhmm(text: str) -> time:
    """``HH:MM`` → 时刻；不合抛 ``GrantInvalid``。"""
    try:
        return time.fromisoformat(text)
    except ValueError as e:
        raise GrantInvalid(f"时刻 {text!r} 不是 HH:MM") from e


def _weekdays(text: str) -> tuple[int, int]:
    """``"1-5"`` → (1, 5)；不合抛 ``GrantInvalid``。"""
    try:
        lo, hi = (int(x) for x in text.split("-"))
    except ValueError as e:
        raise GrantInvalid(f"weekdays {text!r} 要写成 1-5") from e
    if not 1 <= lo <= hi <= 7:
        raise GrantInvalid(f"weekdays {text!r} 要在 1-7")
    return lo, hi


def _check_condition(cond: GrantCondition) -> None:
    """条件的参数要合形状。"""
    params = dict(cond.params)
    if cond.kind == "working_hours":
        if set(params) != {"start", "end", "weekdays"} \
                or _hhmm(params["start"]) >= _hhmm(params["end"]):
            raise GrantInvalid("working_hours 要 start < end 与 weekdays")
        _weekdays(params["weekdays"])
    elif cond.kind == "max_per_week":
        if set(params) != {"n"} or not params["n"].isdigit() or int(params["n"]) < 1:
            raise GrantInvalid("max_per_week 要正整数 n")
    elif params:
        raise GrantInvalid("no_conflict 不带参数")


def _in_hours(params: dict[str, str], window: tuple[datetime, datetime] | None,
              tz: ZoneInfo) -> bool:
    """窗口起止（主人时区）都在工作日的工作时间里，且是同一天。"""
    if window is None:
        return False
    start, end = _hhmm(params["start"]), _hhmm(params["end"])
    lo, hi = _weekdays(params["weekdays"])
    local = [t.astimezone(tz) for t in window]
    if local[0].date() != local[1].date():
        return False
    return all(lo <= t.isoweekday() <= hi and start <= t.time() <= end for t in local)


def _week_start(now: datetime, tz: ZoneInfo) -> datetime:
    """主人时区本周一 00:00。"""
    local = now.astimezone(tz)
    monday = local - timedelta(days=local.weekday())
    return monday.replace(hour=0, minute=0, second=0, microsecond=0)


async def _all_docs(docs: DocumentStore, scope: Scope, collection: str,
                    where: dict[str, Any] | None = None) -> list[Any]:
    """翻完一个集合（按条件）。"""
    out: list[Any] = []
    after: str | None = None
    while True:
        page = await docs.query(scope, collection, where=where, limit=100, after=after)
        out.extend(page.items)
        if page.next_after is None:
            return out
        after = page.next_after


class FakeGrantsApi:
    """存储版 ``GrantsApi`` 兼 ``GrantLookup``：规则同契约稿第 5 节，N2 的真实现过同一套契约。

    授权存在 ``governance.grant``（正文是 pickle，仅测试用），用到存在 ``governance.grant_use``。
    """

    def __init__(self, storage: Storage, agenda: AgendaApi, memory: MemoryApi, *,
                 clock: Callable[[], datetime], profiles: OwnerProfiles,
                 oc_actions: frozenset[str], allow_peer: bool = False) -> None:
        """注入存储、日程（``no_conflict``）、记忆（``relation``）、时钟、主人资料与 OC 命令名。"""
        self._storage = storage
        self._agenda = agenda
        self._memory = memory
        self._clock = clock
        self._profiles = profiles
        self._oc = oc_actions
        self._allow_peer = allow_peer

    # ---- 读写 ----

    async def _tz(self, scope: Scope) -> ZoneInfo:
        """主人时区。"""
        return ZoneInfo((await self._profiles.profile(scope)).timezone)

    async def _load(self, scope: Scope, grant_id: str,
                    docs: DocumentStore | None = None) -> tuple[Grant, int] | None:
        """读一条授权与它的版本（未折算状态）；没有为 None。"""
        doc = await (docs or self._storage.documents).get(scope, _GRANTS, grant_id)
        return None if doc is None else (_unpack(doc.body["blob"]), doc.version)

    async def _require(self, scope: Scope, grant_id: str) -> tuple[Grant, int]:
        """读一条授权（已折算状态）；没有抛 ``GrantNotFound``。"""
        loaded = await self._load(scope, grant_id)
        if loaded is None:
            raise GrantNotFound(f"没有授权 {grant_id}")
        return _effective(loaded[0], self._clock()), loaded[1]

    async def _save(self, scope: Scope, grant: Grant, version: int | None) -> Grant:
        """按版本写回一条授权，交回它。"""
        async with self._storage.unit_of_work(scope) as uow:
            await uow.documents.put(scope, _GRANTS, grant.id, {"blob": _pack(grant)},
                                    label=grant.label, expected_version=version)
        return grant

    async def _candidates(self, scope: Scope, action: str,
                          now: datetime) -> list[tuple[Grant, int]]:
        """此刻生效、``actions`` 含 ``action`` 的授权，最早建的在前。"""
        docs = await _all_docs(self._storage.documents, scope, _GRANTS)
        found = [(_effective(_unpack(d.body["blob"]), now), d.version) for d in docs]
        hits = [(g, v) for g, v in found if g.state == "active" and action in g.scope.actions]
        return sorted(hits, key=lambda gv: (gv[0].created_at, gv[0].id))

    # ---- GrantsApi ----

    async def active(self, scope: Scope) -> list[Grant]:
        """生效中且未到期的授权，最早建的在前。"""
        now = self._clock()
        docs = await _all_docs(self._storage.documents, scope, _GRANTS)
        grants = [_effective(_unpack(d.body["blob"]), now) for d in docs]
        return sorted((g for g in grants if g.state == "active"),
                      key=lambda g: (g.created_at, g.id))

    async def get(self, scope: Scope, grant_id: str) -> Grant | None:
        """按 id 取（已折算状态）。"""
        loaded = await self._load(scope, grant_id)
        return None if loaded is None else _effective(loaded[0], self._clock())

    async def _check_scope(self, scope: Scope, grant_scope: GrantScope, now: datetime) -> None:
        """要比时间、要知道 OC 命令的规则（构造时判不了的）。"""
        if not grant_scope.actions or not set(grant_scope.actions) <= self._oc:
            raise GrantInvalid("授权只能覆盖对外与承诺的命令")
        if not self._allow_peer and any(r.kind == "peer" for r in grant_scope.counterparty_rules):
            raise GrantInvalid("未开启第三版，不支持对另一个玄圃的授权（peer）")
        _check_until(grant_scope.until, now)
        for cond in grant_scope.conditions:
            _check_condition(cond)
        schedule = grant_scope.schedule
        if schedule is not None and schedule.on is not None \
                and schedule.on > grant_scope.until.astimezone(await self._tz(scope)).date():
            raise GrantInvalid("一次性定时的日期不能晚于授权到期那天")

    async def propose(self, scope: Scope, draft: GrantDraft, *,
                      labels: Sequence[Label] = ()) -> Grant:
        """提出一条授权；外来内容不能动授权。"""
        if is_tainted(labels):
            raise GrantInvalid("外来内容不能提出长期授权")
        if not draft.summary.strip() or len(draft.summary) > _SUMMARY_MAX:
            raise GrantInvalid("授权的复述要 1–120 字")
        now = self._clock()
        await self._check_scope(scope, draft.scope, now)
        grant = Grant(id=f"grt_{ULID()}", scope=draft.scope, summary=draft.summary,
                      state="proposed", source_message_id=draft.source_message_id,
                      created_at=now, confirmed_at=None, revoked_at=None,
                      label=Label(scope.compartment, "owner"))
        return await self._save(scope, grant, None)

    async def confirm(self, scope: Scope, grant_id: str) -> Grant:
        """只有提出的能确认。"""
        _owner_only(scope)
        grant, version = await self._require(scope, grant_id)
        if grant.state != "proposed":
            raise GrantStateConflict(f"授权是 {grant.state}，不能确认")
        return await self._save(scope, replace(grant, state="active",
                                               confirmed_at=self._clock()), version)

    async def revoke(self, scope: Scope, grant_id: str) -> Grant:
        """提出的、生效的能收回；立即生效。"""
        _owner_only(scope)
        grant, version = await self._require(scope, grant_id)
        if grant.state not in ("proposed", "active"):
            raise GrantStateConflict(f"授权是 {grant.state}，不能收回")
        return await self._save(scope, replace(grant, state="revoked",
                                               revoked_at=self._clock()), version)

    async def extend(self, scope: Scope, grant_id: str, until: datetime) -> Grant:
        """提出的、生效的能延期；新到期时间同样不超过现在加 365 天。"""
        _owner_only(scope)
        grant, version = await self._require(scope, grant_id)
        if grant.state not in ("proposed", "active"):
            raise GrantStateConflict(f"授权是 {grant.state}，不能延期")
        new_scope = replace(grant.scope, until=until)
        await self._check_scope(scope, new_scope, self._clock())
        return await self._save(scope, replace(grant, scope=new_scope), version)

    async def uses(self, scope: Scope, grant_id: str, *, limit: int = 50) -> list[GrantUse]:
        """用到记录，新的在前。"""
        await self._require(scope, grant_id)
        docs = await _all_docs(self._storage.documents, scope, _USES, {"grant_id": grant_id})
        docs.sort(key=lambda d: (d.body["at"], d.id), reverse=True)
        return [GrantUse(datetime.fromisoformat(d.body["at"]), d.body["decision_id"],
                         d.body["action"], tuple(d.body["counterparty_ids"]))
                for d in docs[:limit]]

    async def covers(self, scope: Scope, *, action: str, counterparty_id: str,
                     now: datetime) -> bool:
        """只看对象规则：有一条生效授权认这个对方就真。"""
        for grant, _ in await self._candidates(scope, action, now):
            if await self._counterparty_ok(scope, grant, counterparty_id):
                return True
        return False

    # ---- 对象规则与条件（match 与 covers 共用） ----

    async def _counterparty_ok(self, scope: Scope, grant: Grant, counterparty_id: str) -> bool:
        """对方满足至少一条对象规则；``peer`` 规则只在同隔间内生效。"""
        same_compartment = grant.label.compartment == scope.compartment
        for rule in grant.scope.counterparty_rules:
            if rule.kind == "peer" and not same_compartment:
                continue
            if await self._rule_ok(scope, rule, counterparty_id):
                return True
        return False

    async def _rule_ok(self, scope: Scope, rule: CounterpartyRule, counterparty_id: str) -> bool:
        """``contact`` 比 id；第三版下 ``peer`` 比 id；``relation`` 只对 ``ent_`` 开头的对方，查它与主人之间这条关系的出处。"""
        if rule.kind == "contact":
            return rule.ref == counterparty_id
        if rule.kind == "peer":
            return self._allow_peer and rule.ref == counterparty_id
        if rule.kind != "relation" or not counterparty_id.startswith("ent_"):
            return False
        relations = await self._memory.related(scope, entity_id=counterparty_id, hops=1)
        return any(r.object_id == SELF_ID and r.predicate == rule.ref and r.provenance in _SOUND
                   for r in relations)

    async def _no_conflict(self, scope: Scope, facts: GateFacts) -> bool:
        """窗口里没有忙的日程（被回应的邀请自己不算）；没有窗口不成立。"""
        if facts.window is None:
            return False
        start, end = facts.window
        for event in await self._agenda.list_events(scope, start, end):
            if event.id != facts.answers and event.busy and event.start < end and event.end > start:
                return False
        return True

    async def _week_uses(self, docs: DocumentStore, scope: Scope, grant_id: str,
                         now: datetime) -> int:
        """本周（主人时区、周一起）这条授权用到的次数。"""
        start = _week_start(now, await self._tz(scope))
        end = start + timedelta(days=7)
        items = await _all_docs(docs, scope, _USES, {"grant_id": grant_id})
        return sum(1 for d in items if start <= datetime.fromisoformat(d.body["at"]) < end)

    async def _under_cap(self, docs: DocumentStore, scope: Scope, grant: Grant,
                         now: datetime) -> bool:
        """每条 ``max_per_week`` 都还没用满。"""
        for cond in grant.scope.conditions:
            if cond.kind == "max_per_week" \
                    and await self._week_uses(docs, scope, grant.id, now) >= int(cond.params["n"]):
                return False
        return True

    async def _conditions_hold(self, scope: Scope, grant: Grant, facts: GateFacts,
                               now: datetime) -> bool:
        """每个条件都成立。"""
        for cond in grant.scope.conditions:
            if cond.kind == "no_conflict" and not await self._no_conflict(scope, facts):
                return False
            if cond.kind == "working_hours" \
                    and not _in_hours(dict(cond.params), facts.window, await self._tz(scope)):
                return False
        return await self._under_cap(self._storage.documents, scope, grant, now)

    # ---- GrantLookup ----

    async def match(self, request: GateRequest, *, now: datetime) -> GrantMatch | None:
        """找此刻能覆盖这次请求的授权：效应相同、每个对方都被认、条件都成立；几条取最早建的。"""
        facts = request.facts
        if request.effect.value not in _GRANTABLE or facts is None or not facts.counterparty:
            return None
        scope = request.scope
        for grant, version in await self._candidates(scope, request.action, now):
            if grant.scope.effect != request.effect.value:
                continue
            if await self._all_counterparties(scope, grant, facts) \
                    and await self._conditions_hold(scope, grant, facts, now):
                return GrantMatch(grant.id, grant.summary, version)
        return None

    async def _all_counterparties(self, scope: Scope, grant: Grant, facts: GateFacts) -> bool:
        """每个对方都满足至少一条对象规则。"""
        for party in facts.counterparty:
            if not await self._counterparty_ok(scope, grant, party.contact_id):
                return False
        return True

    async def mark_used(self, uow: UnitOfWork, scope: Scope, match: GrantMatch, *,
                        decision_id: str, action: str, counterparty_ids: tuple[str, ...],
                        now: datetime) -> bool:
        """在闸门的事务里重验并记一次用到；授权刚被收回、到期、用满或版本变了交回 ``False``。"""
        loaded = await self._load(scope, match.grant_id, uow.documents)
        if loaded is None:
            return False
        grant = _effective(loaded[0], now)
        if grant.state != "active" or not await self._under_cap(uow.documents, scope, grant, now):
            return False
        try:
            # 带 match 时的版本写回：并发的另一次用到、收回都会让这里冲突
            await uow.documents.put(scope, _GRANTS, grant.id, {"blob": _pack(grant)},
                                    label=grant.label, expected_version=match.version)
        except ConflictError:
            return False
        body = {"grant_id": grant.id, "at": now.astimezone(UTC).isoformat(),
                "decision_id": decision_id, "action": action, "counterparty_ids": list(counterparty_ids)}
        await uow.documents.put(scope, _USES, f"gru_{ULID()}", body, label=grant.label,
                                expected_version=None)
        return True
