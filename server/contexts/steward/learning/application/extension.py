"""管家扩展 ``learning``（E2 越用越懂与自己长本事）。

通过 ``composer.extend(StewardExtension, ...)`` 接入管家规划回路，不修改
``server/contexts/steward/application/`` 下的任何热点文件：

- ``planner_tools``：在非外来染污、非定时的一轮提供 ``learning_apply_correction`` 工具；
- ``handle``：委托 ``CorrectionOrchestrator`` 原地改旧记录、校验零脏数据、按需沉淀偏好并发单张 ``UndoCard``；
- ``context``：把纠偏学到的活跃称呼消歧与习惯偏好（只许可信、非 secret，≤ 12 行）注入下一轮规划上下文；
- ``on_intent``：识别四类高频口头纠偏信号并提醒规划器使用受控纠偏工具，避免留下重复脏数据。
"""

from __future__ import annotations

from typing import TYPE_CHECKING

from server.contexts.steward.extensions import (
    MAX_CONTEXT_LINES,
    MAX_LINE,
    ContextLines,
    PlannerTool,
)
from server.contexts.steward.learning.application.correction import (
    ApplyCorrectionArgs,
    CorrectionOrchestrator,
)
from server.contexts.steward.learning.domain.correction_rules import classify_correction

if TYPE_CHECKING:
    from collections.abc import Callable, Sequence

    from pydantic import BaseModel

    from server.contexts.memory.api import Assertion, MemoryApi
    from server.contexts.steward.domain.intent import Intent
    from server.contexts.steward.extensions import TurnHandle
    from server.contexts.steward.learning.events import CorrectionKind
    from server.kernel.scope import Scope

NAME = "learning"
"""扩展注册名。"""
TOOL = "learning_apply_correction"
"""口头纠偏结构化编排工具名。"""

RULES = "\n".join((
    "- 主人口头纠正人名/称呼、日程时间、待办重复或习惯偏好时，调用 learning_apply_correction 原地修改并清理旧错记录，绝不另建一条把错的留在库里。",
    "- 严格区分单次修正（「今天这个会改到三点」）与长期规则（「以后」「每次」「默认」「老张都指张伟」）；单次修正不要写成永久偏好。",
    "- 称呼消歧和习惯偏好沉淀后会立刻进入下一轮上下文，并附一张撤回卡让主人当场看得见、改得了。",
))

_TRUSTED = frozenset({"owner", "verified"})
_KIND_LABEL: dict[CorrectionKind, str] = {
    "referent": "称呼/人物消歧",
    "schedule": "日程改期",
    "todo": "待办修改/合并重复",
    "preference": "习惯偏好",
}


def _is_learning_preference(assertion: Assertion) -> bool:
    """判断一条断言是否属于纠偏学到的可信活跃偏好（称呼消歧或习惯偏好）。"""
    if assertion.state != "active":
        return False
    if assertion.label.trust not in _TRUSTED or assertion.label.sensitivity == "secret":
        return False
    return assertion.predicate.startswith(("pref.referent.", "pref.learning."))


class LearningStewardExtension:
    """管家扩展 ``learning``：实现 ``StewardExtension`` 协议。"""

    name = NAME

    def __init__(
        self,
        *,
        orchestrator: CorrectionOrchestrator,
        memory: Callable[[], MemoryApi],
    ) -> None:
        """注入纠偏编排器与记忆接口。"""
        self._orchestrator = orchestrator
        self._memory = memory

    def rules(self) -> str:
        """接在规划规则后面的纠偏守卫规则。"""
        return RULES

    def planner_tools(self, turn: TurnHandle) -> Sequence[PlannerTool]:
        """本轮染了外来内容、或是没有主人消息的到点一轮不给工具（防外来诱导写偏好）。"""
        if turn.tainted or turn.scheduled:
            return []
        return [
            PlannerTool(
                TOOL,
                "主人口头纠正人物称呼、日程时间、合并重复待办或调整习惯偏好时调用：代码原地更新并核验不留重复脏数据，按需沉淀长期偏好并附单张撤回卡",
                ApplyCorrectionArgs,
            ),
        ]

    async def handle(self, turn: TurnHandle, tool: str, arguments: BaseModel) -> str:
        """执行 ``learning_apply_correction``，交回给模型看的中文结果（绝不含外来原文）。"""
        if tool != TOOL or not isinstance(arguments, ApplyCorrectionArgs):
            return f"没有工具 {tool}。"
        if turn.tainted or turn.scheduled:
            return "本轮含外来内容或无主人原话，不执行纠偏写入。"
        return await self._orchestrator.apply(turn, arguments)

    async def context(self, scope: Scope, owner_text: str) -> ContextLines | None:
        """把纠偏学到的活跃称呼消歧与习惯偏好放进下一轮可信规划上下文（最多 12 行）。"""
        prefs = await self._memory().preferences(scope)
        chosen = [a for a in prefs if _is_learning_preference(a)][:MAX_CONTEXT_LINES]
        if not chosen:
            return None
        lines = tuple(f"{a.predicate}：{a.value}"[:MAX_LINE] for a in chosen)
        labels = tuple(dict.fromkeys(a.label for a in chosen))
        ids = tuple(a.id for a in chosen)
        return ContextLines("纠偏学到的偏好与称呼", lines, labels, assertion_ids=ids)

    async def on_intent(self, turn: TurnHandle, intent: Intent) -> str | None:
        """领会后检测口头纠偏信号，提醒规划器调用受控工具避免留脏数据。"""
        if turn.tainted or turn.scheduled:
            return None
        detected = classify_correction(turn.owner_text)
        if detected is None:
            return None
        label = _KIND_LABEL[detected]
        return (
            f"检测到主人正在进行「{label}」纠偏：请使用 {TOOL} 原地更新或清理旧记录，"
            "确认同身份无重复残留；若只是单次调整切勿写入长期偏好。"
        )


__all__ = ["NAME", "RULES", "TOOL", "LearningStewardExtension"]
