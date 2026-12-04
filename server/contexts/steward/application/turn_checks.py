"""一轮管家里随动作做的检查：建或改日程后找撞车、到外面搜索、先放放（验收 7、11、12）。

- 撞车：``agenda.create_event``/``update_event`` 办成后，按入参的起止调 ``AgendaApi.conflicts``，
  牵涉这条的每处撞车记成本轮的候选（收口时进注意力预算，推出来的接在回复后面）。
- 搜索：搜索词先过与 N4 同一个 ``scrub``（C1 收口）：主人这句话里没提的认识的人名、主人自己的名字、
  联系方式、私事词与记忆里私事断言的值一律删掉，空了就不搜；清洗依据由注入的 ``ScrubPolicies``
  （N4 的 ``PolicySource``）现取，取不全（``ScrubIncomplete``）就不搜、本轮记「到外面不可用」；
  ``labels`` 如实——搜索词用到外来值（``$ext``）或本轮碰过外来内容（``TurnState.tainted``）时带上外部标签，闸门的 R2 据此
  拒绝；只有搜索词纯出自主人这句话时才是 ``(OWNER_LABEL,)``。结果每条进账本，规划只拿句柄。
  没接搜索或搜索用不了，本轮记「到外面不可用」，收口时照实告诉主人。
- 先放放：落成一条 ``parked`` 跟进；本轮碰过外来内容时标外部。
"""

from __future__ import annotations

import logging
from datetime import datetime
from typing import TYPE_CHECKING, Any, Protocol

from pydantic import ValidationError

from server.contexts.steward.application.conflicts import conflict_candidates
from server.contexts.steward.application.planner import FollowUpLaterArgs, WebSearchArgs
from server.contexts.steward.domain.search_terms import ScrubIncomplete, scrub
from server.kernel.connectors.sources import SearchUnavailable
from server.kernel.models.ports import UsagePurpose
from server.kernel.scope import EXTERNAL_LABEL, OWNER_LABEL

if TYPE_CHECKING:
    from collections.abc import Callable, Mapping, Sequence

    from server.contexts.agenda.api import AgendaApi
    from server.contexts.steward.application.planner import ToolCall
    from server.contexts.steward.application.ports import FollowUpSource
    from server.contexts.steward.application.turn_tools import TurnState
    from server.contexts.steward.domain.search_terms import ScrubPolicy
    from server.kernel.commands import CommandResult
    from server.kernel.connectors.sources import WebSearch
    from server.kernel.owner.ports import OwnerProfiles
    from server.kernel.scope import Label, Scope

_log = logging.getLogger(__name__)

EVENT_COMMANDS = frozenset({"agenda.create_event", "agenda.update_event"})
"""办成后要查撞车的命令。"""


class ScrubPolicies(Protocol):
    """搜索词清洗依据的取法（N4 的 ``PolicySource`` 实现它）。"""

    async def policy(self, scope: Scope, owner_text: str,
                     extra_people: Sequence[str] = ()) -> ScrubPolicy:
        """这一次的清洗依据。

        Raises:
            ScrubIncomplete: 记忆多到一次取不全（宁可不搜）。
        """
        ...


def _when(value: Any) -> datetime | None:
    """命令入参里的时间（datetime 或 ISO 串）；没有、不合或不带时区交回 None。"""
    if isinstance(value, datetime):
        at = value
    elif isinstance(value, str):
        try:
            at = datetime.fromisoformat(value)
        except ValueError:
            return None
    else:
        return None
    return at if at.tzinfo is not None and at.utcoffset() is not None else None


def _errors(exc: ValidationError) -> str:
    """参数校验错误的简述（不回显入参）。"""
    return "；".join(f"{'.'.join(str(p) for p in e['loc']) or '(根)'}：{e['msg']}"
                     for e in exc.errors(include_input=False))


class TurnChecks:
    """撞车、搜索与先放放。"""

    def __init__(self, *, agenda: Callable[[], AgendaApi],
                 web_search: Callable[[], WebSearch | None], policies: ScrubPolicies,
                 profiles: Callable[[], OwnerProfiles], followups: FollowUpSource) -> None:
        """注入日程、搜索（没接为 None）、搜索词清洗依据、主人资料（时区）与跟进。"""
        self._agenda = agenda
        self._web_search = web_search
        self._policies = policies
        self._profiles = profiles
        self._followups = followups

    async def timezone(self, scope: Scope) -> str:
        """主人的时区。"""
        return (await self._profiles().profile(scope)).timezone

    # ---- 撞车 ----

    async def after_command(self, state: TurnState, command: str, payload: Mapping[str, Any],
                            labels: Sequence[Label], result: CommandResult) -> None:
        """日程命令办成后查撞车，候选记进本轮。"""
        if command not in EVENT_COMMANDS or not result.ok:
            return
        event_id = result.data.get("id")
        start, end = _when(payload.get("start")), _when(payload.get("end"))
        if not isinstance(event_id, str) or start is None or end is None:
            _log.debug("%s 没给齐 id 与带时区的起止，这次不查撞车", command)
            return
        state.candidates.extend(await conflict_candidates(
            self._agenda(), state.scope, event_id=event_id, start=start, end=end,
            timezone=await self.timezone(state.scope), labels=labels))

    # ---- 搜索 ----

    async def web_search(self, state: TurnState, call: ToolCall) -> str:
        """到外面搜一次：清洗搜索词、如实带标签、结果进账本只给句柄。"""
        resolved, ext_labels = state.ledger.resolve(call.arguments or {})
        try:
            args = WebSearchArgs.model_validate(resolved)
        except ValidationError as exc:
            return f"{call.name} 的参数不合模式：{_errors(exc)}。"
        search = self._web_search()
        if search is None:
            state.outside_unavailable = True
            return "没接联网搜索，这次到外面查不了；回复里照实说没法到外面查。"
        query = await self._scrubbed(state, args.query)
        if query is None:
            state.outside_unavailable = True
            return "记忆太多，搜索词的清洗依据取不全，这次不到外面查；回复里照实说没法到外面查。"
        if not query:
            return "搜索词去掉主人没提过的人名、联系方式与私事后空了，这次不搜。"
        # 本轮碰过外来内容（state.labels 会加上外部），搜索词可能受它影响
        labels = state.labels(*ext_labels)
        try:
            found = await search.search(state.butler_scope, query,
                                        purpose=UsagePurpose.OWNER_TASK, labels=labels)
        except SearchUnavailable as exc:
            state.outside_unavailable = True
            return f"联网搜索用不了（{exc.reason}）；回复里照实说没法到外面查。"
        state.searched = True
        if not found:
            return "到外面搜了，没搜到。"
        handles = [state.ledger.add(obs) for obs in found]
        return (f"搜到 {len(handles)} 条（只给句柄，要看内容调 read_external）："
                + "、".join(handles))

    async def _scrubbed(self, state: TurnState, query: str) -> str | None:
        """与 N4 同一个 ``scrub`` 清洗搜索词：主人这句话是原话，领会里的人名一并算认识的人。

        清洗后空了交回 ``""``；清洗依据取不全交回 None（这次不出网）。
        """
        people = state.intent.people if state.intent else []
        try:
            policy = await self._policies.policy(state.scope, state.message.text, people)
        except ScrubIncomplete:
            _log.warning("搜索词的清洗依据取不全，消息 %s 这次不到外面查", state.message.id)
            return None
        return scrub(query, policy).query

    # ---- 先放放 ----

    async def park(self, state: TurnState, call: ToolCall) -> str:
        """先放放：几天后再提；本轮读过外来内容时这条跟进标 external。"""
        try:
            args = FollowUpLaterArgs.model_validate(call.arguments or {})
        except ValidationError as exc:
            return f"{call.name} 的参数不合模式：{_errors(exc)}。"
        label = EXTERNAL_LABEL if state.tainted else OWNER_LABEL
        f = await self._followups.park(state.scope, ref=args.ref, reason=args.reason,
                                       days=args.days, label=label)
        return f"记下了，{args.days} 天后再提（跟进 {f.id}）。"
