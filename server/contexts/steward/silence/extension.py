"""管家扩展 ``silence``（设计稿第 5.9 节）：规划规则、在等的事进上下文、主人说「先别发」时拦下。

- ``rules()``：发送命令的打算怎么选（对方在等、晚了误事用 ``do``；催人、可发可不发用 ``skip``；拿不准
  ``skip``），主人说某件先别自己办就调 ``silence_hold``；
- ``context``：经命令总线的查询 ``silence.watches`` 列至多 12 件「到点会自己判断的事」；
- 工具 ``silence_hold``：经 ``TurnHandle.run`` 派 ``silence.hold``（染过外来的一轮也给：它只会更保守），
  到点的一轮（没有主人的话）不给；没填判定号时拦最近建的一件在等的事（拦错了也只是多等一件）。
- 不产新卡片：「等我」卡上的 ``wait_until``、``on_silence`` 由 W3-0 加，主人在对话里就看得到。

不 import 治理上下文：只经命令总线（``query`` 由组合模块注入）。
"""

from __future__ import annotations

from datetime import datetime
from typing import TYPE_CHECKING, Any
from zoneinfo import ZoneInfo

from pydantic import BaseModel, ConfigDict, Field

from server.contexts.steward.extensions import ContextLines, PlannerTool
from server.kernel.scope import OWNER_LABEL

if TYPE_CHECKING:
    from collections.abc import Awaitable, Callable, Mapping, Sequence

    from server.contexts.steward.domain.intent import Intent
    from server.contexts.steward.extensions import TurnHandle
    from server.kernel.owner.ports import OwnerProfiles
    from server.kernel.scope import Scope

NAME = "silence"
TOOL = "silence_hold"
RULES = "\n".join((
    "- 派发送类工具时说好主人久不回打算怎么办（if_no_reply / on_silence）：对方在等回音、晚了会误事的"
    "用 do；催人、追问、可发可不发的用 skip；拿不准用 skip。",
    "- 主人说某件在等的事先别自己办（如「那封先别发」），调 silence_hold 拦下，它会一直等主人定。",
))
_MAX_LINES = 12
_INTENT = {"do": "发", "skip": "不办"}



class HoldArgs(BaseModel):
    """``silence_hold`` 的入参。"""

    model_config = ConfigDict(extra="forbid")

    decision_id: str | None = Field(None, min_length=1, max_length=64, description=(
        "在等的那件事的判定号（上下文「到点会自己判断的事」里括号中的号）；不填拦最近的一件"))
    reason: str = Field(min_length=1, max_length=80, description="主人怎么说的（简述）")


class SilenceExtension:
    """管家扩展 ``silence``。"""

    name = NAME

    def __init__(self, *, query: Callable[[Scope, str, Mapping[str, Any]],
                                          Awaitable[Mapping[str, Any]]],
                 profiles: Callable[[], OwnerProfiles], clock: Callable[[], datetime]) -> None:
        """注入命令总线的查询、主人资料（时区）与时钟。"""
        self._query = query
        self._profiles = profiles
        self._clock = clock

    def rules(self) -> str:
        """接在规划规则后面的两行。"""
        return RULES

    def planner_tools(self, turn: TurnHandle) -> Sequence[PlannerTool]:
        """到点的一轮没有主人的话，不给；其余都给（拦下只会更保守）。"""
        if turn.scheduled:
            return []
        return [PlannerTool(TOOL, "主人说某件在等他定的事先别自己办时调：到点也不会自己办，"
                            "一直等主人定", HoldArgs)]

    async def handle(self, turn: TurnHandle, tool: str, arguments: BaseModel) -> str:
        """拦下一件，交回给模型看的一句。"""
        if tool != TOOL or not isinstance(arguments, HoldArgs):
            return f"没有工具 {tool}。"
        decision_id = arguments.decision_id or await self._latest(turn.scope)
        if decision_id is None:
            return "现在没有到点会自己办的事，不用拦。"
        result = await turn.run("silence.hold", {"decision_id": decision_id,
                                                 "reason": arguments.reason},
                                labels=turn.labels())
        if not result.ok:
            return f"没拦下：{result.reason or '这件不在等了'}。"
        summary = str(result.data.get("summary") or "这件")
        return f"好，{summary}到点不会自己办，一直等主人定。"

    async def _latest(self, scope: Scope) -> str | None:
        """最近建的一件在等的事（主人说「那封先别发」多半指它；拦错了也只是更保守）。"""
        found = await self._query(scope, "silence.watches", {"state": "waiting"})
        watches = list(found.get("watches", []))
        return str(watches[-1]["decision_id"]) if watches else None

    async def context(self, scope: Scope, owner_text: str) -> ContextLines | None:
        """到点会自己判断的事，至多 12 行；没有交回 None。"""
        found = await self._query(scope, "silence.watches", {"state": "waiting"})
        watches = list(found.get("watches", []))[:_MAX_LINES]
        if not watches:
            return None
        tz = ZoneInfo((await self._profiles().profile(scope)).timezone)
        lines = tuple(self._line(w, tz) for w in watches)
        return ContextLines("到点会自己判断的事", lines, (OWNER_LABEL,))

    def _line(self, watch: Mapping[str, Any], tz: ZoneInfo) -> str:
        """一行：「{summary}——到 {时刻} 没回就{发/不办}（{decision_id}）」。"""
        at = datetime.fromisoformat(str(watch["wait_until"])).astimezone(tz)
        intent = _INTENT[str(watch["on_silence"])]  # 在等（waiting）的盯守一定说好了 do 或 skip
        line = (f"{watch['summary']}——到 {at.month}月{at.day}日 {at:%H:%M} 没回就{intent}"
                f"（{watch['decision_id']}）")
        return line[:200]

    async def on_intent(self, turn: TurnHandle, intent: Intent) -> str | None:
        """领会之后不加话。"""
        return None


__all__ = ["NAME", "RULES", "TOOL", "HoldArgs", "SilenceExtension"]
