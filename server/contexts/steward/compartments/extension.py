"""成员侧组织隔间管家扩展（O3，实现 ``StewardExtension``）。

提供两个规划工具：
1. ``compartments_respond_assignment``：回应组织派来的交办（接下/推掉/商量改期/交付成果），
   先由代码固定模板剥离任何私事理由（医院、体检、孩子、家事等），只把结构化状态与建议时间经
   ``compartments.respond_assignment`` 命令过闸发回组织；
2. ``compartments_cross_use``：当主人明确要求把源隔间（如组织 A 或私人隔间）的摘要用于另一个隔间或
   另一家组织时，先核对源隔间未退出，再显式附带源隔间 ``Label(source_comp, "owner")`` 调用目标命令，
   自然触发第三版闸门 **R14** 停下等主人当次确认，并向对话附上一张 ``CrossCompartmentCard``。
"""

from __future__ import annotations

import re
from typing import TYPE_CHECKING, Any, Literal

from pydantic import BaseModel, ConfigDict, Field

from server.contexts.steward.domain.messages import CrossCompartmentCard, OrgItemCard
from server.contexts.steward.extensions import ContextLines, PlannerTool
from server.kernel.errors import InvalidRequestError
from server.kernel.scope import OWNER_LABEL, Compartment, Label

if TYPE_CHECKING:
    from collections.abc import Callable, Sequence

    from server.contexts.governance.compartments_api import CompartmentsApi
    from server.contexts.steward.domain.intent import Intent
    from server.contexts.steward.extensions import TurnHandle
    from server.kernel.scope import Scope

NAME = "compartments"
TOOL_RESPOND = "compartments_respond_assignment"
TOOL_CROSS_USE = "compartments_cross_use"

RULES = "\n".join((
    "- 回应组织派来的交办时用 compartments_respond_assignment：只传结构化动作（接下/推掉/改期/交付）、"
    "建议时间或成果摘要，绝不把主人看病、家事等私事理由写进发给组织的内容。",
    "- 跨隔间使用某家组织或私人隔间的信息时，用 compartments_cross_use 显式标明源隔间，交由闸门 R14 "
    "请主人当次确认；绝不把 A 组织的信息悄悄带给 B 组织。",
    "- 已退出的组织隔间不得读取、检索或引用。",
))

_CONTEXT_MAX = 12
_TIME_TOKEN_RE = re.compile(
    r"(?:"
    r"\d{4}-\d{2}-\d{2}(?:[T\s]\d{2}:\d{2}(?::\d{2})?(?:Z|[+-]\d{2}:\d{2})?)?"
    r"|\d{1,2}月\d{1,2}[日号](?:[上下]午|中午|晚上)?(?:\d{1,2}[:点时]\d{0,2})?"
    r"|(?:下下周|下周|本周|这周|周|星期)[一二三四五六日天](?:[上下]午|中午|晚上)?(?:\d{1,2}[:点时]\d{0,2})?"
    r"|(?:今天|明天|后天|大后天)(?:[上下]午|中午|晚上)?(?:\d{1,2}[:点时]\d{0,2})?"
    r"|\d{1,2}:\d{2}"
    r")"
)
_PRIVATE_HINT_RE = re.compile(
    r"(医院|看病|体检|孩子|家人|家里|父母|生病|私人|私事|请假|手术|陪护|感冒|发烧|聚餐|约会)"
)


class RespondAssignmentToolArgs(BaseModel):
    """``compartments_respond_assignment`` 工具入参（不收私人理由字段）。"""

    model_config = ConfigDict(extra="forbid")

    realm_id: str = Field(min_length=1, description="组织隔间编号")
    assignment_id: str = Field(min_length=1, description="组织交办编号")
    action: Literal["accepted", "declined", "reschedule", "deliver"] = Field(
        description="回应动作：accepted / declined / reschedule / deliver"
    )
    proposed_time: str | None = Field(
        None, description="改期建议时间（仅日期或时段，不得含私事理由）"
    )
    outcome_summary: str | None = Field(
        None, description="交付成果时的客观摘要（不含私人信息）"
    )
    artifact_ids: list[str] = Field(
        default_factory=list, description="交付成果对应的文件或成果编号"
    )


class CrossUseToolArgs(BaseModel):
    """``compartments_cross_use`` 工具入参：显式声明跨隔间携带源隔间标签执行目标命令。"""

    model_config = ConfigDict(extra="forbid")

    source_compartment: str = Field(
        min_length=1,
        description="源隔间标识：'private' 或 'realm:<realm_id>'",
    )
    target_command: str = Field(
        min_length=1,
        description="要执行的目标领域命令名（如 compartments.respond_assignment 或 outbound.send_message）",
    )
    target_payload: dict[str, Any] = Field(
        default_factory=dict,
        description="目标命令的结构化入参",
    )
    summary: str = Field(
        min_length=1,
        max_length=200,
        description="给主人看的一句话跨隔间使用摘要",
    )


def _parse_compartment_str(raw: str) -> Compartment:
    """解析 ``private`` 或 ``realm:<realm_id>``。"""
    text = raw.strip()
    if text == "private":
        return Compartment.private()
    if text.startswith("realm:"):
        rid = text[len("realm:") :].strip()
        if rid and not any(ch.isspace() for ch in rid):
            return Compartment("realm", rid)
    raise InvalidRequestError(f"不合法的隔间标识：{raw!r}")


def _format_compartment(comp: Compartment) -> str:
    """格式化为 ``private`` 或 ``realm:<realm_id>``。"""
    if comp.kind == "private":
        return "private"
    return f"realm:{comp.realm_id}"


def scrub_assignment_response(args: RespondAssignmentToolArgs) -> dict[str, Any]:
    """把工具入参清洗为发往 ``compartments.respond_assignment`` 的固定结构化载荷。

    代码级保证：只放 ``realm_id``、``assignment_id``、``action`` 与清洗后的 ``proposed_time`` /
    ``outcome_summary`` / ``artifact_ids``，绝不把私人看病、家事或对话原话带进组织信封。
    """
    payload: dict[str, Any] = {
        "realm_id": args.realm_id.strip(),
        "assignment_id": args.assignment_id.strip(),
        "action": args.action,
        "artifact_ids": ",".join(a.strip() for a in args.artifact_ids if a.strip()),
    }
    if args.action == "reschedule":
        raw_time = (args.proposed_time or "").strip()
        if _PRIVATE_HINT_RE.search(raw_time):
            tokens = _TIME_TOKEN_RE.findall(raw_time)
            if not tokens:
                raise InvalidRequestError("改期建议时间不能包含私事理由，请只写目标时间")
            payload["proposed_time"] = tokens[-1][:64]
        elif raw_time:
            payload["proposed_time"] = raw_time[:64]
        else:
            raise InvalidRequestError("商量改期需要给出建议时间")
    elif args.action == "deliver":
        summary = (args.outcome_summary or "").strip()
        if not summary:
            raise InvalidRequestError("交付成果需要给出成果摘要")
        if _PRIVATE_HINT_RE.search(summary):
            raise InvalidRequestError("交付成果摘要不能包含个人私事信息")
        payload["outcome_summary"] = summary[:300]
    return payload


class CompartmentsStewardExtension:
    """管家扩展 ``compartments``：成员侧组织协作与跨隔间 R14 衔接。"""

    name = NAME

    def __init__(self, *, compartments: Callable[[], CompartmentsApi]) -> None:
        """注入隔间公开端口（延迟取）。"""
        self._compartments = compartments

    def rules(self) -> str:
        """接在管家规划规则后的三条隔间铁律。"""
        return RULES

    def planner_tools(self, turn: TurnHandle) -> Sequence[PlannerTool]:
        """到点的一轮（无主人对话）不给工具；正常对话轮给出组织回应与跨隔间取用工具。"""
        if turn.scheduled:
            return []
        return [
            PlannerTool(
                TOOL_RESPOND,
                "以结构化状态回应组织交办（接下/推掉/商量改期/交付成果），自动剥离任何私事理由。",
                RespondAssignmentToolArgs,
            ),
            PlannerTool(
                TOOL_CROSS_USE,
                "把另一个隔间的摘要显式带上源隔间标签执行目标动作，由闸门 R14 请主人当次确认。",
                CrossUseToolArgs,
            ),
        ]

    async def handle(self, turn: TurnHandle, tool: str, arguments: BaseModel) -> str:
        """分派扩展工具；返回值绝不含外来观测原文。"""
        if tool == TOOL_RESPOND and isinstance(arguments, RespondAssignmentToolArgs):
            return await self._handle_respond(turn, arguments)
        if tool == TOOL_CROSS_USE and isinstance(arguments, CrossUseToolArgs):
            return await self._handle_cross_use(turn, arguments)
        return f"没有工具 {tool}。"

    async def _handle_respond(
        self,
        turn: TurnHandle,
        args: RespondAssignmentToolArgs,
    ) -> str:
        """回应组织交办：染了外来内容时直接拒绝，否则经清洗后走命令总线过闸。"""
        if turn.tainted:
            return "本轮碰过外来内容，不能直接替你回应组织交办。"
        comp = Compartment("realm", args.realm_id.strip())
        if not await self._compartments().is_active_compartment(turn.scope.owner_id, comp):
            return "这个组织隔间不存在或已退出，不能回应它的交办。"
        payload = scrub_assignment_response(args)
        result = await turn.run(
            "compartments.respond_assignment",
            payload,
            labels=turn.labels(),
        )
        if result.waiting and result.decision_id is not None:
            return "这条组织交办回应已停在闸门前，等你确认后再发出。"
        if not result.ok:
            return f"组织交办回应没发成：{result.reason or '被闸门拦下'}。"
        state = str(result.data.get("state", args.action))
        turn.add_card(
            OrgItemCard(
                item_kind="assignment",
                ref_id=args.assignment_id,
                org_name=args.realm_id,
                seat_name=None,
                summary=f"已回传组织交办状态：{state}",
                due_at=None,
                state=state,
            )
        )
        return f"已按固定结构化格式回传组织（状态：{state}），未附带任何私事说明。"

    async def _handle_cross_use(
        self,
        turn: TurnHandle,
        args: CrossUseToolArgs,
    ) -> str:
        """跨隔间使用：核对源隔间活跃，附上源隔间标签过闸，停在 R14 时出 ``CrossCompartmentCard``。"""
        if turn.tainted:
            return "本轮碰过外来内容，不能发起跨隔间使用。"
        source_comp = _parse_compartment_str(args.source_compartment)
        if not await self._compartments().is_active_compartment(
            turn.scope.owner_id, source_comp
        ):
            return "源组织隔间不存在或已退出，不能读取或跨隔间引用。"
        carried = Label(source_comp, "owner")
        labels = (*turn.labels(), carried)
        result = await turn.run(
            args.target_command,
            args.target_payload,
            labels=labels,
        )
        if result.waiting and result.decision_id is not None:
            from_str = _format_compartment(source_comp)
            to_str = _format_compartment(turn.scope.compartment)
            turn.add_card(
                CrossCompartmentCard(
                    decision_id=result.decision_id,
                    summary=args.summary,
                    from_compartments=(from_str,),
                    to_compartment=to_str,
                    state="waiting",
                )
            )
            return "这件事要把别的隔间的内容带过去，已经停在闸门 R14 等你当次确认。"
        if not result.ok:
            return f"跨隔间操作未执行：{result.reason or '被闸门拒绝'}。"
        return "操作已按当前隔间完成。"

    async def context(self, scope: Scope, owner_text: str) -> ContextLines | None:
        """把当前活跃的组织隔间清单放进规划上下文；当前处于已退出隔间时不给任何组织上下文。"""
        api = self._compartments()
        if scope.compartment.kind == "realm" and not await api.is_active_compartment(
            scope.owner_id, scope.compartment
        ):
            return None
        active = await api.list_compartments(scope, include_exited=False)
        if not active:
            return None
        lines = tuple(
            f"{rec.display_name}（realm:{rec.compartment.realm_id}，{rec.kind}）"[:200]
            for rec in active[:_CONTEXT_MAX]
        )
        return ContextLines("已加入的组织隔间", lines, (OWNER_LABEL,))

    async def on_intent(self, turn: TurnHandle, intent: Intent) -> str | None:
        """领会之后不追加文字。"""
        return None


__all__ = [
    "NAME",
    "RULES",
    "TOOL_CROSS_USE",
    "TOOL_RESPOND",
    "CompartmentsStewardExtension",
    "CrossUseToolArgs",
    "RespondAssignmentToolArgs",
    "scrub_assignment_response",
]
