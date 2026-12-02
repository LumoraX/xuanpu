"""管家一轮处理的上下文：谁、哪条 trace、本轮允许用哪些材料、产出了什么。

工具处理函数只拿得到内核的线程标识；平台按线程标识找回本轮上下文，身份与权限都从这里取，
不从模型参数取。
"""

from __future__ import annotations

import asyncio
import logging
from dataclasses import dataclass, field
from typing import TYPE_CHECKING, Any

from server.kernel.errors import PermissionDeniedError

if TYPE_CHECKING:
    from collections.abc import Callable

    from server.contexts.steward.assistant.reminders import RouteOutcome
    from server.contexts.steward.butler.file_answer import FileQuestion
    from server.contexts.steward.butler.groups.divergence import Rating
    from server.contexts.steward.butler.models import DispatchRecord
    from server.contexts.steward.butler.todo_enrichment import TodoEnrichment
    from server.contexts.steward.butler.wake_models import AnswerSource
    from server.contexts.workshop.work_tasks.models import InputFile
    from server.kernel.owner.tenancy import Principal
    from server.kernel.telemetry.tracing.models import TraceOwner


logger = logging.getLogger(__name__)

@dataclass
class WakeContext:
    """被唤醒的一轮：哪次派工、匠人这一轮说了什么、能否代答、代答可用的出处原文。

    Attributes:
        dispatch: 被唤醒的派工。
        artisan_text: 匠人这一轮的回复（数据）。
        can_answer: 宿主能接收答复（会话承载且这一轮正常结束）。
        corpus: 代答出处原文，按出处类别。
        answer: 管家拟代答的内容与出处（经 ``answer_artisan`` 登记并已初核）。
        question: 管家拟转问员工的问题（经 ``ask_user`` 登记）。
        proxy_rejected: 管家试过代答但不合规（匠人在提问，又不能代答，只能转问）。
    """

    dispatch: DispatchRecord
    artisan_text: str
    can_answer: bool
    passed: bool = False
    corpus: dict[str, str] = field(default_factory=dict)
    answer: tuple[str, AnswerSource] | None = None
    question: str | None = None
    proxy_rejected: bool = False


@dataclass
class CompareContext:
    """会诊比对的一轮（R5-D1）：参与比对的成员数，以及经 ``rate_divergence`` 登记的评级。"""

    members: int
    rating: Rating | None = None


@dataclass
class ButlerTurn:
    """一轮管家处理。

    Attributes:
        who: 已认证的员工。
        request_id: 员工这条输入的幂等标识。
        trace_id: 本次请求的 trace（派工记录挂在它上面）。
        timezone: 员工的时区。
        materials: 员工本次明确提供的文件版本；派工只能从中选。
        proposal: 本轮提出的待确认草稿（每轮最多一个）。
        dispatches: 本轮建立或回放的派工。
        root_span: 管家根执行的 span 标识（``ex.<execution_id>``），见到根执行开始后才有。
        user_text: 员工这句话的原文（答复待处理项时原样转给匠人，不用模型改写的文本）。
        wake: 被唤醒的一轮的上下文；员工输入触发的一轮为 None。
        answered: 本轮答复了的待处理项。
        groups: 本轮建立或回放的编组标识（R5-D）。
        compare: 会诊比对的一轮的上下文；其余轮次为 None。
    """

    who: Principal
    request_id: str
    trace_id: str
    timezone: str
    materials: tuple[InputFile, ...] = ()
    proposal: RouteOutcome | None = None
    dispatches: list[DispatchRecord] = field(default_factory=list)
    root_span: str | None = None
    root_seen: asyncio.Event = field(default_factory=asyncio.Event)
    user_text: str = ""
    wake: WakeContext | None = None
    answered: list[str] = field(default_factory=list)
    groups: list[str] = field(default_factory=list)
    executed_actions: list[dict[str, Any]] = field(default_factory=list)
    compare: CompareContext | None = None
    deadline: asyncio.Timeout | None = None
    """本轮可改期的时限（R6-B）；``extend_turn`` 经它延长。"""
    started_at: float = 0.0
    """本轮开始时的事件循环时间；延长不超过它加 ``max_turn_seconds``。"""
    on_text: Callable[[str], None] | None = None
    """回复文本增量的监听（R7 流式回执）；不改变回复本身，监听出错不影响本轮。"""
    on_step: Callable[[str], None] | None = None
    """过程步骤的监听（工具开始/完成等实时进度）；监听出错不影响本轮。"""
    on_focus: Callable[[dict[str, Any]], None] | None = None
    """任务板焦点更新监听（ADR 0024）；推送实时 focus 与步骤快照给纯 Web SSE。"""
    on_plan: Callable[[str], None] | None = None
    """工具前开场规划预告监听（与末轮最终交付物理分离，走独立 SSE ``event: plan``）。"""
    merged_request_ids: tuple[str, ...] = ()
    """若本轮由强制插入合并产生，记录被合并的全部请求标识。"""
    prior_in_flight: dict[str, Any] | None = None
    """阶段 3 保护性合并时继承的在途派工/编组摘要。"""
    todo_enrichment: TodoEnrichment | None = None
    """文件待办的限定补全，只有明确选择了待办的输入设置。"""
    file_question: FileQuestion | None = None
    """仅回答文件选区，只可读取锁定的来源版本。"""
    file_delivery: bool = False
    """整理任务使用注入的版本化材料，关闭通用操作工具。"""
    delivery_research: bool = False
    """独立公开搜索轮没有私人材料输入。"""
    delivery_search_sources: list[dict[str, Any]] = field(default_factory=list)
    """只保存来自搜索工具协议事件的出处。"""

    def note_focus(self, board_snapshot: dict[str, Any]) -> None:
        """把最新任务板快照推送给流式订阅者。"""
        if self.on_focus is None:
            return
        try:
            self.on_focus(board_snapshot)
        except Exception:
            logger.exception("管家任务板焦点监听失败")

    def note_plan(self, plan_text: str) -> None:
        """把工具前的一句话规划推送给流式订阅者，不混入最终回复落盘。"""
        if self.on_plan is None or not plan_text.strip():
            return
        try:
            self.on_plan(plan_text.strip())
        except Exception:
            logger.exception("管家规划预告监听失败")

    def heard(self, delta: str) -> None:
        """把一段回复文本交给监听者；监听者自己的错误只记日志。"""
        if self.on_text is None or not delta:
            return
        try:
            self.on_text(delta)
        except Exception:
            logger.exception("管家回复增量监听失败")

    def note_step(self, step: str) -> None:
        """把一条过程步骤交给流式订阅者，让员工实时看到管家当前动作。"""
        if self.on_step is None or not step:
            return
        try:
            self.on_step(step)
        except Exception:
            logger.exception("管家过程步骤监听失败")

    def has_output(self) -> bool:
        """本轮是否产出了回复之外的结果（草稿、自主办理、派工、答复、代答或转问）。"""
        wake = self.wake
        return (self.proposal is not None or bool(self.executed_actions)
                or bool(self.dispatches) or bool(self.answered)
                or bool(self.groups)
                or (self.compare is not None and self.compare.rating is not None)
                or (wake is not None and (wake.answer is not None or wake.question is not None)))

    def note_root(self, span_id: str) -> None:
        """记下根执行 span；只记第一次。"""
        if self.root_span is None:
            self.root_span = span_id
            self.root_seen.set()

    def owner(self) -> TraceOwner:
        """本轮归属；管家只为员工工作，没有员工身份是装配错误。"""
        from server.kernel.telemetry.tracing.models import TraceOwner

        if self.who.tenant_id is None or self.who.user_id is None:
            raise PermissionDeniedError("管家需要员工身份")
        return TraceOwner(tenant_id=self.who.tenant_id, user_id=self.who.user_id)

    def dispatch_request_id(self) -> str:
        """本轮下一个派工的幂等标识：同一输入重试时按相同顺序得到相同标识，不会重复派工。"""
        return f"{self.request_id}:d{len(self.dispatches) + 1}"

    def action_request_id(self) -> str:
        """本轮下一个自主办理动作的幂等标识：同轮重试按顺序复用。"""
        return f"{self.request_id}:a{len(self.executed_actions) + 1}"


class TurnRegistry:
    """线程标识 → 本轮上下文。只在本进程内、只在一轮处理期间有效。"""

    def __init__(self) -> None:
        """空登记表。"""
        self._turns: dict[str, ButlerTurn] = {}

    def bind(self, thread_id: str, turn: ButlerTurn) -> None:
        """登记；同一线程不能同时属于两轮。"""
        if thread_id in self._turns:
            raise RuntimeError("管家线程已在处理另一轮")
        self._turns[thread_id] = turn

    def unbind(self, thread_id: str) -> None:
        """本轮结束后注销。"""
        self._turns.pop(thread_id, None)

    def get(self, thread_id: str) -> ButlerTurn | None:
        """按线程找本轮上下文；找不到返回 None，由调用方明确报错。"""
        return self._turns.get(thread_id)
