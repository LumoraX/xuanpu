"""管家扩展 ``grants``（设计稿第 5.5 节）：「这种事别问我」的两种理解与生效授权的规划上下文。

- 工具 ``grants_propose``：本轮染了外来内容、或是没有主人消息的到点一轮时不给；
- ``handle`` 按代码分流（``reading.classify``）：钱与审批不建任何东西；主人地盘里的记成偏好
  （``memory.set_preference``，一张 ``UndoCard``）；对外、承诺的复述成一张待确认的 ``GrantCard``
  （``grants.propose``）；混着的拆开，两句各说清按哪种理解；
- 授权缩小不了范围就不给：有判不了的限定（「重要的」）、对象认不准（两个老张）、没说对谁，都不建卡，
  交回一句问主人的话——绝不悄悄放宽；
- 确认、收回、延期不给管家（``grants.`` 在拒绝清单里，处理函数另查主人本人）。
"""

from __future__ import annotations

from datetime import datetime
from typing import TYPE_CHECKING, Any

from server.contexts.steward.domain.messages import GrantCard, UndoCard
from server.contexts.steward.extensions import ContextLines, PlannerTool
from server.contexts.steward.grants.reading import classify, family
from server.contexts.steward.grants.tools import ProposeArgs
from server.kernel.scope import OWNER_LABEL

if TYPE_CHECKING:
    from collections.abc import Callable, Sequence

    from pydantic import BaseModel

    from server.contexts.governance.api import GrantsApi
    from server.contexts.steward.domain.intent import Intent
    from server.contexts.steward.extensions import TurnHandle
    from server.kernel.connectors.outbound import OutboundChannel, OutboundDirectory
    from server.kernel.gate.ports import EffectClass
    from server.kernel.scope import Scope

NAME = "grants"
TOOL = "grants_propose"
MONEY_TEXT = "钱和审批不能长期授权，到时还是每次问你。"
PREFERENCE_PREFIX = "按偏好理解：只管你自己地盘里的事，"
RULES = "\n".join((
    "- 主人说「以后这类事别问我」时，调 grants_propose 把动作、对象、条件、期限写清；由代码判断是"
    "主人自己地盘里的偏好，还是要主人确认的长期授权，回复时说明按哪一种理解。",
    "- 长期授权只能是对谁、做什么、到什么时候，加「不冲突」「工作时间」「每周至多几次」三种条件；"
    "主人说的别的限定（如「重要的」）原样写进 unjudgeable，不要自己换成别的条件。",
    "- 授权卡要主人确认才生效；确认之前照常一件件问。",
    "- 钱和审批不能长期授权。",
))
_CHANNELS: dict[str, OutboundChannel] = {
    "outbound.respond_invite": "invite", "outbound.send_invite": "invite",
    "outbound.send_mail": "mail", "outbound.send_message": "message",
}
_MAX_VALUE = 2000
_CONTEXT_MAX = 12


class GrantsExtension:
    """管家扩展 ``grants``。"""

    name = NAME

    def __init__(self, *, grants: Callable[[], GrantsApi],
                 directory: Callable[[], OutboundDirectory | None],
                 effect_of: Callable[[str], EffectClass | None],
                 clock: Callable[[], datetime]) -> None:
        """注入授权服务、认人目录（没接时为 None）、命令效应查询与时钟。"""
        self._grants = grants
        self._directory = directory
        self._effect_of = effect_of
        self._clock = clock

    def rules(self) -> str:
        """接在规划规则后面的四行。"""
        return RULES

    def planner_tools(self, turn: TurnHandle) -> Sequence[PlannerTool]:
        """染了外来内容、到点的一轮不给工具（外来内容不能动授权，到点的一轮没有主人的话）。"""
        if turn.tainted or turn.scheduled:
            return []
        return [PlannerTool(TOOL, "主人说「以后这类事别问我」时，把它写成结构：动作（命令名）、"
                            "对谁、条件、到期；代码决定记偏好还是出一张待确认的授权卡", ProposeArgs)]

    async def handle(self, turn: TurnHandle, tool: str, arguments: BaseModel) -> str:
        """按代码分流，交回给模型看的一两句话（不含外来原文）。"""
        if not isinstance(arguments, ProposeArgs) or tool != TOOL:
            return f"没有工具 {tool}。"
        reading = classify(arguments.actions, self._effect_of)
        if reading.verdict == "refuse":
            return MONEY_TEXT
        if reading.verdict == "unknown":
            return f"不认识这些动作：{'、'.join(reading.unknown)}；没建任何东西。"
        parts: list[str] = []
        if reading.preference:
            parts.append(await self._preference(turn, reading.preference))
        if reading.grant:
            parts.append(await self._grant(turn, arguments, reading.grant))
        return "\n".join(parts)

    async def _preference(self, turn: TurnHandle, actions: tuple[str, ...]) -> str:
        """主人地盘里的部分：按族各记一条偏好，各一张撤回卡。"""
        value = (turn.owner_text or "这类事不用问我")[:_MAX_VALUE]
        families = sorted({family(a) for a in actions})
        for fam in families:
            result = await turn.run("memory.set_preference", {
                "predicate": f"pref.no_ask.{fam}", "value": value,
                "applies_to": "owner_domain"}, labels=turn.labels())
            if not result.ok:
                return f"偏好没记成：{result.reason or '被拒了'}"
            if result.undo is not None:
                turn.add_card(UndoCard(result.undo.undo_id,
                                       f"{PREFERENCE_PREFIX}{fam} 这类事不再问你",
                                       result.undo.expires_at))
        return f"{PREFERENCE_PREFIX}记成了偏好（{'、'.join(families)}），不用你确认，随时能撤回。"

    async def _grant(self, turn: TurnHandle, args: ProposeArgs, actions: tuple[str, ...]) -> str:
        """对外的部分：缩小不了范围就问；都清楚了才复述成一张待确认的授权卡。"""
        if args.unjudgeable:
            said = "、".join(f"「{u}」" for u in args.unjudgeable)
            return (f"{said}这一条我没法自己判断，还是每次问你；要是只限某几个人，我可以按人来。")
        if not args.people and args.relation is None:
            return "对谁？说清是哪几位（或哪一类关系），我再复述成卡给你确认。"
        problem = await self._check_people(turn.scope, args.people, actions)
        if problem is not None:
            return problem
        result = await turn.run("grants.propose", self._payload(turn, args, actions),
                                labels=turn.labels())
        if not result.ok:
            return f"授权卡没建成：{result.reason or '被拒了'}"
        view: dict[str, Any] = result.data
        turn.add_card(GrantCard(
            grant_id=view["id"], state="proposed", summary=view["summary"],
            counterparty=tuple(c["label"] for c in view["counterparty"]),
            actions=tuple(a["title"] for a in view["actions"]),
            conditions=tuple(c["text"] for c in view["conditions"]),
            until=datetime.fromisoformat(view["until"]), reading="grant"))
        return (f"按长期授权理解：{view['summary']}。这是要对外办的事，卡在你确认之后才生效，"
                "确认之前我照常一件件问你。")

    async def _check_people(self, scope: Scope, people: list[str],
                            actions: tuple[str, ...]) -> str | None:
        """每个称呼恰好认出一位；不然交回要问主人的一句（不建卡）。"""
        if not people:
            return None
        directory = self._directory()
        if directory is None:
            return "对外渠道还没接，我认不了人；先在「连接」里连上，再给我这条授权。"
        channels = {_CHANNELS.get(a) for a in actions}
        channel = next(iter(channels)) if len(channels) == 1 else None
        for name in people:
            found = await directory.resolve(scope, name, channel=channel)
            if not found:
                return f"我认不出「{name}」是谁，先在「人与关系」里记下他，或换个称呼。"
            if len(found) > 1:
                return f"哪位{name}？通讯录里有 {len(found)} 位，说清是哪一位我再复述成卡。"
        return None

    @staticmethod
    def _payload(turn: TurnHandle, args: ProposeArgs, actions: tuple[str, ...]) -> dict[str, Any]:
        """工具入参 → ``grants.propose`` 的入参。"""
        payload: dict[str, Any] = {"actions": list(actions), "people": ",".join(args.people),
                                   "source_message_id": turn.message_id}
        if args.relation is not None:
            payload["relation"] = args.relation
        for cond in args.conditions:
            p = cond.params
            if cond.kind == "no_conflict":
                payload["no_conflict"] = True
            elif cond.kind == "working_hours":
                # 入参模型已校验三键都在（ConditionArg），这里不补默认值
                payload["working_hours"] = f"{p['start']}-{p['end']}"
                payload["weekdays"] = p["weekdays"]
            else:
                payload["max_per_week"] = int(p["n"])
        if args.until is not None:
            payload["until"] = args.until.isoformat()
        if args.schedule is not None:
            s = args.schedule
            payload.update({"schedule_kind": s.kind, "schedule_day": s.day, "schedule_at": s.at,
                            "schedule_brief": s.brief,
                            "schedule_on": s.on.isoformat() if s.on else None})
        return payload

    async def context(self, scope: Scope, owner_text: str) -> ContextLines | None:
        """生效的授权至多 12 条，每条一行复述加「还剩 N 天」；没有交回 None。"""
        active = await self._grants().active(scope)
        if not active:
            return None
        now = self._clock()
        lines = tuple(f"{g.summary}（还剩 {max(0, (g.scope.until - now).days)} 天）"[:200]
                      for g in active[:_CONTEXT_MAX])
        return ContextLines("生效的长期授权", lines, (OWNER_LABEL,))

    async def on_intent(self, turn: TurnHandle, intent: Intent) -> str | None:
        """领会之后不加话。"""
        return None


__all__ = ["MONEY_TEXT", "NAME", "PREFERENCE_PREFIX", "RULES", "TOOL", "GrantsExtension"]
