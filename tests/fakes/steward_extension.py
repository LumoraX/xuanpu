"""测试用的管家扩展 ``ProbeExtension``（契约稿第 14 节第 5 条）：验证扩展点接进一轮管家。

名字 ``probe``；一个工具 ``probe_echo``（入参 ``text``，可选 ``limit_outside`` 让本轮不再到外面、
``candidate`` 加一条 ``interest`` 候选）；``context`` 交回一块「测试块」（一行「第一行」，说到断言
``asr_1``，标主人）；``on_intent`` 交回「扩展看过了」。各钩子被调时记一笔，供测试断言。
"""

from __future__ import annotations

from dataclasses import dataclass, field
from typing import TYPE_CHECKING

from pydantic import BaseModel, ConfigDict, Field

from server.contexts.steward.domain.attention import Candidate
from server.contexts.steward.extensions import ContextLines, PlannerTool
from server.kernel.scope import OWNER_LABEL

if TYPE_CHECKING:
    from collections.abc import Sequence

    from server.contexts.steward.domain.intent import Intent
    from server.contexts.steward.extensions import TurnHandle
    from server.kernel.scope import Scope

PROBE_BLOCK = ContextLines("测试块", ("第一行",), (OWNER_LABEL,), ("asr_1",))
"""``ProbeExtension.context`` 缺省交回的一块。"""
PROBE_INTENT_TEXT = "扩展看过了"
"""``ProbeExtension.on_intent`` 交回的文字。"""
PROBE_RULES = "- 测试扩展的规则：要回声就调 probe_echo。"
"""``ProbeExtension.rules`` 交回的规则。"""


class EchoArgs(BaseModel):
    """``probe_echo`` 的入参。"""

    model_config = ConfigDict(extra="forbid")

    text: str = Field(min_length=1, max_length=200)
    limit_outside: bool = False
    candidate: str | None = Field(None, min_length=1, max_length=200)


@dataclass
class ProbeExtension:
    """测试扩展：一个回声工具、一块上下文、一句领会后的话；记下每次被调。"""

    name: str = "probe"
    block: ContextLines | None = PROBE_BLOCK
    handled: list[EchoArgs] = field(default_factory=list)
    context_calls: list[str] = field(default_factory=list)
    intents: list[Intent] = field(default_factory=list)

    def rules(self) -> str:
        """一行规则。"""
        return PROBE_RULES

    def planner_tools(self, turn: TurnHandle) -> Sequence[PlannerTool]:
        """只有 ``probe_echo``。"""
        return [PlannerTool(f"{self.name}_echo", "原样回声一句话（测试用）", EchoArgs)]

    async def handle(self, turn: TurnHandle, tool: str, arguments: BaseModel) -> str:
        """回声；按入参降外出、加一条候选。"""
        assert isinstance(arguments, EchoArgs)
        self.handled.append(arguments)
        if arguments.limit_outside:
            turn.limit_outside()
        if arguments.candidate is not None:
            turn.add_candidate(Candidate(
                stable_id=f"probe-{turn.message_id}", kind="interest", ref=None,
                evidence_ref=turn.message_id, summary=arguments.candidate, urgency=0.9))
        return f"回声：{arguments.text}"

    async def context(self, scope: Scope, owner_text: str) -> ContextLines | None:
        """交回设定的一块（缺省「测试块」）。"""
        self.context_calls.append(owner_text)
        return self.block

    async def on_intent(self, turn: TurnHandle, intent: Intent) -> str | None:
        """领会之后说一句「扩展看过了」。"""
        self.intents.append(intent)
        return PROBE_INTENT_TEXT
