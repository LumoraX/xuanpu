"""查证的命令与查询（设计稿第 4 节、第 5.3–5.6 节；契约稿第 13.1、13.2 节）。

``inquiry.open``（主人、管家）：

- 碰过外来内容的不开（外来内容引出的查证会被 R2 拒，也不该由它引出；产品目标第 3 节）；
- 执行者是主人 → ``trigger=owner_form``、现在就查（后台跑，见 ``background``）；执行者是管家 → ``trigger``
  取入参（缺省 ``gap``，受每天上限管）；别的执行者不许开；
- 管家要现在查一次（搜索接着）、或要盯着：凭本轮扩展按代码判定写下的出网许可（``adapters/permits.py``；
  经命令目录直接调也一样，没有许可就拒）；
- 搜索词在开的那一刻按那一句原话清洗后存下（主人在「更多」里开的，原话就是他自己填的问题与搜索词；
  管家开的取许可里的主人原话与领会出的人名）；管家当轮跑的（``inline``）原样存下，出网前由扩展按本轮
  主人原话经 ``ScrubbedSearch`` 清洗；
- 线索（``urgency=lead``）存成 ``shelved(not_urgent)``，只发 ``InquiryShelved``，不发 ``InquiryOpened``；
- 管家要现在查一次的必须是本线扩展当轮来跑（``inline``）；搜索没接 → ``shelved(no_outside)``；
- ``trigger=gap`` 当天（主人本地日）已查满 ``max_gap_per_day`` 件 → ``shelved(budget)``，不出声；
- ``from_lead`` 给了：原线索转 ``open``，不另开；
- 盯着：同时至多 ``max_watches`` 条（多了抛 ``too_many_watches``）；``until`` 缺省 30 天、最长 90 天；
  排第一个定时（``inquiry:<id>``，24 小时后）。

``inquiry.cancel`` 只许主人（拒绝清单之外的第二道）：停掉在跑的、撤掉盯着的定时，发
``InquiryShelved(cancelled)``。``inquiry.list`` 交回 ``InquiryView``。
"""

from __future__ import annotations

from dataclasses import replace
from datetime import timedelta
from typing import TYPE_CHECKING, Any

from server.contexts.steward.inquiry.adapters import documents as store
from server.contexts.steward.inquiry.adapters.permits import Permit, current
from server.contexts.steward.inquiry.application.deps import (
    WATCH_TOPIC,
    due_payload,
    timer_key,
)
from server.contexts.steward.inquiry.domain import model as m
from server.contexts.steward.inquiry.forms import (
    CANCEL,
    OPEN,
    CancelInput,
    InquiryNotFound,
    ListParams,
    OpenInput,
    TooManyWatches,
    query,
    spec,
)
from server.kernel.commands import CommandResult
from server.kernel.errors import ConflictError, InvalidRequestError, PermissionDeniedError
from server.kernel.gate.policy import is_tainted

if TYPE_CHECKING:
    from collections.abc import Awaitable, Callable

    from pydantic import BaseModel

    from server.contexts.steward.inquiry.application.deps import InquiryDeps
    from server.kernel.commands import CommandContext, CommandSpec, QuerySpec
    from server.kernel.scope import Scope

_STATES = {"open": ("open", "running"), "resolved": ("resolved", "failed", "cancelled"),
           "shelved": ("shelved",)}


def is_owner(scope: Scope) -> bool:
    """执行者是主人本人。"""
    return scope.actor.kind == "owner" and scope.actor.id == scope.owner_id


def view_json(inq: m.Inquiry) -> dict[str, Any]:
    """``InquiryView``（契约稿第 13.1 节）；末尾加 ``watch``（盯到哪天、查了几次、变化几次）。"""
    w = inq.watch
    return {
        "id": inq.id, "question": inq.question, "kind": inq.kind, "urgency": inq.urgency,
        "state": inq.state,
        "findings": [{"text": f.text, "provenance": f.provenance, "assertion_id": f.assertion_id,
                      "sources": [{"title": f.source.title, "url": f.source.url,
                                   "fetched_at": store.iso(f.source.fetched_at)}]}
                     for f in inq.findings],
        "agreeing_sources": inq.agreeing_sources, "searches_used": inq.searches_used,
        "max_searches": inq.max_searches, "opened_at": store.iso(inq.opened_at),
        "resolved_at": store.iso(inq.resolved_at),
        "next_check_at": None if w is None else store.iso(w.next_check_at),
        "commission_id": inq.commission_id,
        "watch": None if w is None else {"until": store.iso(w.until), "checks": w.checks,
                                         "changes": w.changes, "rule": w.rule},
    }


def opened_event(inq: m.Inquiry) -> tuple[str, dict[str, Any]]:
    """``InquiryOpened`` 的载荷。"""
    return ("steward.InquiryOpened", {
        "inquiry_id": inq.id, "kind": inq.kind, "urgency": inq.urgency, "trigger": inq.trigger,
        "question": inq.question[:120], "max_searches": inq.max_searches})


def shelved_event(inq: m.Inquiry, reason: m.ShelvedReason) -> tuple[str, dict[str, Any]]:
    """``InquiryShelved`` 的载荷。"""
    return ("steward.InquiryShelved", {"inquiry_id": inq.id, "reason": reason})


class InquiryCommands:
    """两条命令、一条查询。"""

    def __init__(self, deps: InquiryDeps, *,
                 cancel_job: Callable[[Scope, str], Awaitable[None]] | None = None) -> None:
        """注入共用依赖与取消调研派工的函数（没接工坊为 None）。"""
        self._d = deps
        self._cancel_job = cancel_job

    # ---- inquiry.open ----

    async def open(self, scope: Scope, payload: BaseModel, ctx: CommandContext) -> CommandResult:
        """开一件查证（见模块说明的各条）。"""
        assert isinstance(payload, OpenInput)
        if is_tainted(ctx.labels):
            raise PermissionDeniedError("外来内容引出的查证不开")
        trigger = self._trigger(scope, payload)
        permit = await self._permit(scope, payload, trigger, ctx)
        if payload.from_lead is not None:
            return await self._revive(scope, payload, trigger, permit)
        inq = await self._draft(scope, payload, trigger, permit)
        state, events = await self._initial(scope, inq, payload, permit)
        inq = replace(inq, **state)
        await store.create(self._d.storage(), scope, inq, events)
        if inq.kind == "watch":
            await self._schedule(scope, inq)
        return CommandResult(ok=True, data=view_json(inq))

    @staticmethod
    def _trigger(scope: Scope, payload: OpenInput) -> m.Trigger:
        """谁开的：主人 → owner_form；管家 → 入参（缺省 gap）；别人不许。"""
        if is_owner(scope):
            return "owner_form"
        if scope.actor.kind != "butler":
            raise PermissionDeniedError("只有主人或管家能开查证")
        return payload.trigger or "gap"

    async def _permit(self, scope: Scope, payload: OpenInput, trigger: m.Trigger,
                      ctx: CommandContext) -> Permit | None:
        """管家要现在查一次（搜索接着）、或要盯着：凭本轮扩展写下的出网许可（安全评审 B1）。

        主人自己开的、记成线索的、搜索没接的不要许可（都不会出网）。

        Raises:
            InvalidRequestError: 要许可却没有（过期、或要盯着而许可没写盯着）。
        """
        if trigger == "owner_form":
            return None
        watch = payload.kind == "watch"
        now_once = not watch and (payload.urgency or "now") == "now"
        if not watch and not (now_once and await self._d.search.connected(scope)):
            return None
        permit = await current(self._d.storage().documents, scope, self._d.clock())
        if permit is None or not permit.same_turn(ctx.idempotency_key) \
                or (watch and not permit.watch):
            raise InvalidRequestError(
                "这一句不该到外面查：要查、要盯着的得是主人这句话里明说的（或明摆着要查的）")
        return permit

    async def _draft(self, scope: Scope, payload: OpenInput, trigger: m.Trigger,
                     permit: Permit | None) -> m.Inquiry:
        """按入参起草一件（状态待定），搜索词按开的那一句原话清洗后存下。"""
        if trigger == "owner_form":
            source_text = " ".join([payload.question, *payload.terms])
        else:
            source_text = "" if permit is None else permit.owner_text
        people = () if permit is None else permit.people
        if payload.inline and trigger != "owner_form":
            # 当轮由扩展跑：出网前按本轮主人原话清洗（``ScrubbedSearch``），这里没有原话可依
            terms: tuple[str, ...] = tuple(payload.terms)
            scrubbed: tuple[tuple[str, int], ...] = ()
        else:
            terms, scrubbed = await self._clean(scope, source_text, payload.terms, people)
        urgency = "now" if trigger == "owner_form" or payload.kind == "watch" \
            else (payload.urgency or "now")
        return m.Inquiry(
            id=m.new_inquiry_id(), kind=payload.kind, urgency=urgency, trigger=trigger,
            question=payload.question, subject=payload.subject, aspect=payload.aspect,
            terms=terms, state="open", opened_at=self._d.clock(),
            max_searches=self._d.section.max_searches, scrubbed=scrubbed,
            watch=self._watch(payload), source_text=source_text, source_people=people,
            subject_kind=payload.subject_kind,
            background=bool(payload.background and trigger == "gap"))

    async def _clean(self, scope: Scope, owner_text: str, raw: list[str],
                     people: tuple[str, ...] = ()
                     ) -> tuple[tuple[str, ...], tuple[tuple[str, int], ...]]:
        """搜索词按这次的依据清洗；空了的丢掉，只记删了几处、为什么。"""
        policy = await self._d.policies.policy(scope, owner_text, people)
        kept: list[str] = []
        counts: dict[str, int] = {}
        for term in raw:
            out = self._d.search.clean(term, policy)
            for reason in out.removed:
                counts[reason] = counts.get(reason, 0) + 1
            if out.query:
                kept.append(out.query)
        return tuple(kept), tuple(sorted(counts.items()))

    def _watch(self, payload: OpenInput) -> m.WatchState | None:
        """盯着的初始进度：规则、阈值、盯到哪天、第一次检查的时刻。"""
        if payload.kind != "watch":
            return None
        now = self._d.clock()
        sec = self._d.section
        until = payload.until or now + timedelta(days=sec.watch_default_days)
        if until > now + timedelta(days=sec.watch_max_days):
            raise InvalidRequestError(f"until：最长盯 {sec.watch_max_days} 天")
        if until <= now:
            raise InvalidRequestError("until：要在现在之后")
        rule = payload.watch_rule
        kind = "changed" if rule is None else rule.kind
        threshold = None if rule is None else rule.threshold
        if kind != "changed" and threshold is None:
            raise InvalidRequestError(f"watch_rule：{kind} 要有阈值")
        return m.WatchState(rule=kind, threshold=threshold, until=until,
                            next_check_at=now + self._d.interval())

    async def _initial(self, scope: Scope, inq: m.Inquiry, payload: OpenInput,
                       permit: Permit | None
                       ) -> tuple[dict[str, Any], list[tuple[str, dict[str, Any]]]]:
        """定初始状态与要发的事件。"""
        if inq.kind == "watch":
            await self._check_watch_room(scope)
            return {}, [opened_event(inq)]
        if inq.urgency == "lead":
            return self._shelf(inq, "not_urgent")
        if not await self._d.search.connected(scope):
            return self._shelf(inq, "no_outside")
        if inq.trigger != "owner_form":
            _require_turn_token(payload, permit, allow_background=inq.trigger == "gap")
        if inq.trigger == "gap" and await self._gaps_today(scope) >= self._d.section.max_gap_per_day:
            return self._shelf(inq, "budget")
        return {}, [opened_event(inq)]

    @staticmethod
    def _shelf(inq: m.Inquiry, reason: m.ShelvedReason
               ) -> tuple[dict[str, Any], list[tuple[str, dict[str, Any]]]]:
        """记成线索：状态与 ``InquiryShelved``。"""
        return {"state": "shelved", "shelved_reason": reason}, [shelved_event(inq, reason)]

    async def _check_watch_room(self, scope: Scope) -> None:
        """同时盯着的到上限就拒。"""
        live = await store.query(self._d.storage().documents, scope,
                                 where={"kind": "watch", "state": {"$in": ["open", "running"]}})
        if len(live) >= self._d.section.max_watches:
            raise TooManyWatches(f"已经同时盯着 {len(live)} 条，最多 {self._d.section.max_watches}"
                                 " 条；先取消一条再开")

    async def _gaps_today(self, scope: Scope) -> int:
        """主人本地今天已经去查了几件明摆着要查的（不算搁下的线索）。"""
        start = await self._d.today_start(scope)
        found = await store.query(self._d.storage().documents, scope, where={"trigger": "gap"})
        return sum(1 for i in found if i.opened_at >= start and i.urgency == "now"
                   and i.state != "shelved")

    async def _revive(self, scope: Scope, payload: OpenInput, trigger: m.Trigger,
                      permit: Permit | None) -> CommandResult:
        """线索被再次提起、现在要查：原线索转 open（问题、对象、那一面换成这一轮的），不另开。

        只有扩展当轮来跑（带对令牌）才能复活；明摆着要查的同样受每天上限管。
        """
        if trigger == "owner_form" or payload.kind != "once" or payload.urgency == "lead":
            raise InvalidRequestError("from_lead：只能由管家当轮接着查")
        _require_inline(payload, permit)
        if trigger == "gap" and await self._gaps_today(scope) >= self._d.section.max_gap_per_day:
            raise InvalidRequestError("今天明摆着要查的已经查够了")
        events: list[tuple[str, dict[str, Any]]] = []

        def change(cur: m.Inquiry) -> m.Inquiry:
            """复活；不是没查的线索抛冲突。"""
            try:
                alive = m.revive(cur, terms=tuple(payload.terms) or cur.terms, trigger=trigger,
                                 purpose=cur.purpose, commission_id=cur.commission_id)
            except m.InvalidTransition as exc:
                raise ConflictError(str(exc)) from exc
            alive = replace(alive, question=payload.question,
                            subject=payload.subject or alive.subject,
                            aspect=payload.aspect or alive.aspect)
            events[:] = [opened_event(alive)]
            return alive

        done = await store.update(self._d.storage(), scope, payload.from_lead or "", change,
                                  events=lambda _: events)
        if done is None:
            raise InquiryNotFound("没有这条线索")
        return CommandResult(ok=True, data=view_json(done))

    async def _schedule(self, scope: Scope, inq: m.Inquiry) -> None:
        """排第一次检查（载荷带约定的时刻：同一定时投两次时只处理一次）。"""
        assert inq.watch is not None and inq.watch.next_check_at is not None
        await self._d.scheduler().schedule(
            scope, key=timer_key(inq.id), at=inq.watch.next_check_at, topic=WATCH_TOPIC,
            payload=due_payload(inq.id, inq.watch.next_check_at))

    # ---- inquiry.cancel ----

    async def cancel(self, scope: Scope, payload: BaseModel,
                     ctx: CommandContext) -> CommandResult:
        """主人取消一件：停掉在跑的、撤掉盯着的定时。"""
        assert isinstance(payload, CancelInput)
        if not is_owner(scope):
            raise PermissionDeniedError("取消查证只能由主人本人来")
        now = self._d.clock()

        def change(cur: m.Inquiry) -> m.Inquiry:
            """取消；已结束的抛冲突。"""
            try:
                return m.cancel(cur, now)
            except m.InvalidTransition as exc:
                raise ConflictError(str(exc)) from exc

        done = await store.update(self._d.storage(), scope, payload.inquiry_id, change,
                                  events=lambda i: [shelved_event(i, "cancelled")])
        if done is None:
            raise InquiryNotFound("没有这件查证")
        await self._d.scheduler().cancel(scope, key=timer_key(done.id))
        if done.job_id is not None and self._cancel_job is not None:
            await self._cancel_job(scope, done.job_id)
        return CommandResult(ok=True, data=view_json(done))

    # ---- inquiry.list ----

    async def list_view(self, scope: Scope, params: BaseModel) -> dict[str, Any]:
        """按状态列（最新开的在前），或按 id 取一件（没有抛 ``inquiry_not_found``）。"""
        assert isinstance(params, ListParams)
        docs = self._d.storage().documents
        if params.id is not None:
            found = await store.load(docs, scope, params.id)
            if found is None:
                raise InquiryNotFound("没有这件查证")
            return {"inquiries": [view_json(found.value)]}
        where = None if params.state == "all" else {"state": {"$in": list(_STATES[params.state])}}
        rows = await store.query(docs, scope, where=where)
        return {"inquiries": [view_json(i) for i in rows[:params.limit]]}

    def command_specs(self) -> list[CommandSpec]:
        """两条命令。"""
        return [spec(OPEN, OpenInput, self.open, ("查证", "Check something"), "create"),
                spec(CANCEL, CancelInput, self.cancel, ("取消查证", "Cancel a check"), "modify")]

    def query_specs(self) -> list[QuerySpec]:
        """一条查询。"""
        return [query(self.list_view)]


def _require_inline(payload: OpenInput, permit: Permit | None) -> None:
    """管家要现在查一次的只能由扩展当轮来跑：带对本轮许可里的令牌（模型经命令目录拿不到）。"""
    if permit is None or not payload.inline or payload.inline != permit.token:
        raise InvalidRequestError("管家要现在查一次的，当轮用 inquiry_check 查")


def _require_turn_token(payload: OpenInput, permit: Permit | None, *,
                        allow_background: bool) -> None:
    """管家开一次性查证：须由扩展凭本轮许可令牌当轮直查或后台补全（模型经命令目录拿不到）。"""
    if permit is not None and payload.inline and payload.inline == permit.token:
        return
    if allow_background and permit is not None and payload.background \
            and payload.background == permit.token:
        return
    raise InvalidRequestError("管家要现在查一次的，当轮用 inquiry_check 查")


def started(inq: m.Inquiry, *, purpose: m.Purpose, commission_id: str | None) -> m.Inquiry:
    """开始跑：``open → running``，记下用途与委托。"""
    return replace(m.start(inq), purpose=purpose, commission_id=commission_id)


__all__ = ["InquiryCommands", "is_owner", "opened_event", "shelved_event", "started",
           "view_json"]
