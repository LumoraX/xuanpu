"""组织管家认知扩展 ``OrganizationStewardExtension``（O2 设计稿第 2、5.1 节）。

严格隔离个人与组织：
- ``rules()`` 永远返回 ``""``（不污染个人主人的系统提示词）；
- ``context()``、``planner_tools()``、``on_intent()``、``handle()`` 仅当
  ``OwnerProfile.kind == "organization"`` 时激活；个人主人下恒返回 ``None`` / ``()``；
- 仅导入 ``server.contexts.organization.api`` 与 ``steward`` / ``kernel``，不跨上下文导入内部实现。
"""

from __future__ import annotations

from datetime import datetime
from typing import TYPE_CHECKING, Any

from pydantic import BaseModel, ConfigDict, Field

from server.contexts.steward.domain.messages import OrgItemCard
from server.contexts.steward.extensions import ContextLines, PlannerTool
from server.contexts.steward.organization.goal_alignment import (
    detect_goal_conflicts,
    format_goals_and_seats,
)
from server.kernel.scope import OWNER_LABEL, OwnerId

if TYPE_CHECKING:
    from collections.abc import Callable, Sequence

    from server.contexts.organization.api import OrganizationApi
    from server.contexts.steward.domain.intent import Intent
    from server.contexts.steward.extensions import TurnHandle
    from server.kernel.owner.ports import OwnerProfiles
    from server.kernel.scope import Scope

NAME = "organization"
"""扩展名。"""
TOOL = "organization_dispatch"
"""组织管家拆派交办到席位的规划工具名。"""
_CACHE_LIMIT = 1024


class DispatchSeatArgs(BaseModel):
    """``organization_dispatch`` 工具入参。"""

    model_config = ConfigDict(extra="forbid")

    seat_id: str = Field(min_length=1, max_length=64)
    brief: str = Field(min_length=1, max_length=500)
    due_at: str | None = Field(default=None, max_length=64)


class OrganizationStewardExtension:
    """组织管家认知扩展：个人主人下零工具、零上下文、零提示词。"""

    name = NAME

    def __init__(
        self,
        *,
        org: Callable[[], OrganizationApi],
        profiles: Callable[[], OwnerProfiles],
        clock: Callable[[], datetime],
        is_org_hint: Callable[[OwnerId], bool] | None = None,
    ) -> None:
        """注入组织接口、主人资料、时钟与可选同步组织判断提示。"""
        self._org = org
        self._profiles = profiles
        self._clock = clock
        self._is_org_hint = is_org_hint
        self._org_cache: dict[OwnerId, bool] = {}

    def _remember_kind(self, owner_id: OwnerId, is_org: bool) -> None:
        """缓存本进程已查过的主人类型（有界，不泄露跨主人内容）。"""
        if len(self._org_cache) >= _CACHE_LIMIT and owner_id not in self._org_cache:
            self._org_cache.pop(next(iter(self._org_cache)))
        self._org_cache[owner_id] = is_org

    async def _is_org(self, scope: Scope) -> bool:
        """异步核对当前作用域主人是否为组织玄圃并更新同步缓存。"""
        prof = await self._profiles().profile(scope)
        is_org = prof.kind == "organization"
        self._remember_kind(scope.owner_id, is_org)
        return is_org

    def _is_org_sync(self, scope: Scope) -> bool:
        """同步判断当前轮是否为组织玄圃（先看本轮前 ``context`` 写入的缓存，再看提示回调）。"""
        cached = self._org_cache.get(scope.owner_id)
        if cached is not None:
            return cached
        if self._is_org_hint is not None:
            return self._is_org_hint(scope.owner_id)
        return False

    def rules(self) -> str:
        """全局规划规则永远为空，保证个人主人零提示词污染；组织准则放进组织专属上下文块。"""
        return ""

    def planner_tools(self, turn: TurnHandle) -> Sequence[PlannerTool]:
        """仅在组织主人下提供 ``organization_dispatch``；个人主人返回空元组。"""
        if not self._is_org_sync(turn.scope):
            return ()
        return (
            PlannerTool(
                TOOL,
                "把管理员交代的事拆派到组织里负责该职责的席位（不派给具体个人）",
                DispatchSeatArgs,
            ),
        )

    async def context(self, scope: Scope, owner_text: str) -> ContextLines | None:
        """仅组织主人下注入当前生效目标（≤ 5 条）与席位表；个人主人返回 ``None``。"""
        if not await self._is_org(scope):
            return None
        goals = await self._org().active_goals(scope)
        seats = await self._org().list_seats(scope)
        lines = format_goals_and_seats(goals, seats)
        return ContextLines(title="组织目标与席位", lines=lines, labels=(OWNER_LABEL,))

    async def on_intent(self, turn: TurnHandle, intent: Intent) -> str | None:
        """组织主人下检测新交代与现有高优先级目标的冲突，生成 ``Concern`` 候选先指出再办。"""
        if not await self._is_org(turn.scope):
            return None
        goals = await self._org().active_goals(turn.scope)
        seats = await self._org().list_seats(turn.scope)
        conflicts = detect_goal_conflicts(
            goals, seats, turn.owner_text, today=self._clock().date(),
        )
        if not conflicts:
            return None
        for cand in conflicts:
            turn.add_candidate(cand)
        titles = "、".join(c.summary for c in conflicts)
        return f"目标冲突提醒：{titles}。请先向管理员说明哪条目标受影响，再给出排期选项。"

    async def handle(self, turn: TurnHandle, tool: str, arguments: BaseModel) -> str:
        """执行 ``organization_dispatch``：走命令总线派活到席位，附 ``OrgItemCard``。"""
        if not await self._is_org(turn.scope):
            return "当前不是组织玄圃，不能派活到组织席位。"
        if tool != TOOL or not isinstance(arguments, DispatchSeatArgs):
            return f"没有工具 {tool}。"

        payload: dict[str, Any] = {
            "seat_id": arguments.seat_id,
            "brief": arguments.brief,
            "commission_id": turn.commission_id,
            "due_at": arguments.due_at,
        }
        result = await turn.run("organization.dispatch_seat", payload, labels=turn.labels())
        if not result.ok:
            return f"派活到席位没办成：{result.reason or '被闸门或规则拦下了'}。"

        data = result.data
        prof = await self._profiles().profile(turn.scope)
        seats = await self._org().list_seats(turn.scope)
        seat_name = next(
            (s.name for s in seats if str(s.seat_id) == arguments.seat_id),
            arguments.seat_id,
        )
        raw_due = data.get("due_at")
        due_dt = datetime.fromisoformat(raw_due) if isinstance(raw_due, str) else None
        asg_id = str(data.get("assignment_id", ""))
        turn.add_card(
            OrgItemCard(
                item_kind="assignment",
                ref_id=asg_id,
                org_name=prof.display_name,
                seat_name=seat_name,
                summary=arguments.brief[:200],
                due_at=due_dt,
                state=str(data.get("state", "dispatched")),
            ),
        )
        return f"已把这件事派到席位「{seat_name}」（交办号 {asg_id}）。"


__all__ = ["NAME", "TOOL", "DispatchSeatArgs", "OrganizationStewardExtension"]
