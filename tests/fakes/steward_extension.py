"""测试用的管家扩展 ``ProbeExtension``（契约稿第 14 节第 5 条）：验证扩展点接进一轮管家。

名字 ``probe``；一个工具 ``probe_echo``（入参 ``text``，可选 ``limit_outside`` 让本轮不再到外面、
``candidate`` 加一条 ``interest`` 候选）；``context`` 交回一块「测试块」（一行「第一行」，说到断言
``asr_1``，标主人）；``on_intent`` 交回「扩展看过了」。各钩子被调时记一笔，供测试断言。

另有 ``SenderExtension``（名字 ``sender``，工具 ``sender_send``）：经 ``TurnHandle.run`` 派一条对外的
示例命令 ``demo.send``（``demo_send_spec`` 造它，``OUTWARD``、带 ``facts`` 钩子），供「到点办的事」
与扩展点契约验证 OC 命令的来源与等我卡。
"""

from __future__ import annotations

from dataclasses import dataclass, field
from typing import TYPE_CHECKING

from pydantic import BaseModel, ConfigDict, Field

from server.contexts.steward.domain.attention import Candidate
from server.contexts.steward.extensions import ContextLines, PlannerTool
from server.kernel.commands import CommandContext, CommandResult, CommandSpec
from server.kernel.forms import form_from_model
from server.kernel.gate.ports import Counterparty, EffectClass, GateFacts
from server.kernel.scope import OWNER_LABEL

if TYPE_CHECKING:
    from collections.abc import Sequence

    from server.contexts.steward.domain.intent import Intent
    from server.contexts.steward.extensions import TurnHandle
    from server.kernel.scope import Scope

DEMO_SEND = "demo.send"
"""``SenderExtension`` 派的示例对外命令。"""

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


def _label(zh: str, en: str) -> dict[str, object]:
    """表单字段的中英文案。"""
    return {"label": {"zh": zh, "en": en}}


class DemoSendInput(BaseModel):
    """示例对外发送 ``demo.send`` 的入参。"""

    model_config = ConfigDict(extra="forbid")

    to: str = Field(min_length=1, max_length=40, json_schema_extra=_label("发给", "To"))
    text: str = Field(min_length=1, max_length=200, json_schema_extra=_label("内容", "Text"))


def demo_send_spec(calls: list[CommandContext]) -> CommandSpec:
    """示例对外发送：``OUTWARD``、目标是 ``to``，``facts`` 从入参算对方与正文；办时记下上下文。"""

    async def send(scope: Scope, model: BaseModel, ctx: CommandContext) -> CommandResult:
        """记下上下文，办成。"""
        calls.append(ctx)
        return CommandResult(ok=True, data={"sent": True})

    async def facts(scope: Scope, model: BaseModel) -> GateFacts:
        """对方是 ``to``，正文是 ``text``，渠道消息，拟稿号固定。"""
        args = model if isinstance(model, DemoSendInput) else DemoSendInput.model_validate(model)
        return GateFacts(counterparty=(Counterparty(f"c:{args.to}", args.to),),
                         content=(args.text,), channel="message", draft_ref="drf_demo")

    return CommandSpec(name=DEMO_SEND, input_model=DemoSendInput, handler=send,
                       form=form_from_model(DemoSendInput, section="matters"),
                       effect=EffectClass.OUTWARD, title={"zh": "发消息", "en": "Send"},
                       change="create", target_field="to", facts=facts)


class SendArgs(BaseModel):
    """``sender_send`` 的入参。"""

    model_config = ConfigDict(extra="forbid")

    to: str = Field(min_length=1, max_length=40)
    text: str = Field(min_length=1, max_length=200)


@dataclass
class SenderExtension:
    """测试扩展：``sender_send`` 经 ``TurnHandle.run`` 派 ``demo.send``（久不回打算照办）。"""

    name: str = "sender"
    results: list[CommandResult] = field(default_factory=list)

    def rules(self) -> str:
        """没有规则。"""
        return ""

    def planner_tools(self, turn: TurnHandle) -> Sequence[PlannerTool]:
        """只有 ``sender_send``。"""
        return [PlannerTool(f"{self.name}_send", "给别人发一条消息（测试用）", SendArgs)]

    async def handle(self, turn: TurnHandle, tool: str, arguments: BaseModel) -> str:
        """派 ``demo.send``；只说办没办、等不等主人，不回显正文。"""
        assert isinstance(arguments, SendArgs)
        result = await turn.run(DEMO_SEND, arguments.model_dump(), labels=turn.labels(),
                                on_silence="do")
        self.results.append(result)
        if result.waiting:
            return f"先给主人看（判定 {result.decision_id}）。"
        return "发出去了。" if result.ok else "没发成。"

    async def context(self, scope: Scope, owner_text: str) -> ContextLines | None:
        """不给上下文。"""
        return None

    async def on_intent(self, turn: TurnHandle, intent: Intent) -> str | None:
        """不说什么。"""
        return None
