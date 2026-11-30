"""被唤醒的一轮管家（R5-C2）：复核匠人结果，必要时代答或转问。

- 管家只拿到数据：原请求、任务说明、匠人这一轮的回复、确定性检查结果。
- 复核文本只作「辅助判断」，不改变确定性结论：没通过就是没通过。
- 代答由 ``answer_artisan`` 登记，平台按出处规则再核一次；不合规的一律改为转问员工。
- 预算超限、模型不可用或这一轮失败时不复核，只按确定性结论交付（并如实说明）。
"""

from __future__ import annotations

import json
import logging
from datetime import datetime
from typing import TYPE_CHECKING, Any
from zoneinfo import ZoneInfo

from server.contexts.steward.butler.budget import ButlerBudgetError, TraceUsage, check_butler_turn
from server.contexts.steward.butler.engine import TurnTimeout
from server.contexts.steward.butler.limits import budget_config
from server.contexts.steward.butler.proxy import check_proxy
from server.contexts.steward.butler.task_board import board_view
from server.contexts.steward.butler.turn import ButlerTurn, WakeContext
from server.kernel.errors import NotFoundError, PlatformError
from server.kernel.telemetry.tracing.models import TERMINAL_STATES
from spec.localization import display_name_for

if TYPE_CHECKING:
    from server.contexts.steward.butler.engine import ButlerEngines
    from server.contexts.steward.butler.models import DispatchRecord
    from server.contexts.steward.butler.wake_models import ButlerEvent, WakeDecision
    from server.kernel.owner.tenancy import Principal
    from server.kernel.telemetry.tracing.models import TraceOwner
    from server.platform import Platform

logger = logging.getLogger(__name__)
REVIEW_MAX = 1500


class Reviewer:
    """用管家引擎跑被唤醒的一轮。"""

    def __init__(self, platform: Platform, engines: ButlerEngines) -> None:
        """依赖由平台注入。"""
        self._platform = platform
        self._engines = engines

    async def review(self, who: Principal, event: ButlerEvent, dispatch: DispatchRecord,
                     base: WakeDecision, *, can_answer: bool) -> WakeDecision:
        """在确定性结论上加复核；能代答或需转问时改写动作，不改写验收结论。"""
        owner = TraceOwnerOf.of(dispatch)
        try:
            config = await budget_config(self._platform, owner, dispatch.trace_id)
            check_butler_turn(config, await self._usage(owner, dispatch))
        except ButlerBudgetError as exc:
            logger.info("管家复核跳过（%s）", exc.reason)
            return base
        corpus = await self.corpus(who, dispatch)
        wake = WakeContext(dispatch=dispatch, artisan_text=base.artisan_text or "",
                           can_answer=can_answer, passed=base.passed, corpus=corpus)
        settings = await self._platform.workspace.settings(who)
        auto_personal = bool(settings.get("auto_execute_personal", True))
        raw_tz = str(settings.get("timezone") or "Asia/Shanghai")
        try:
            tz_info = ZoneInfo(raw_tz)
            tz_name = raw_tz
        except (KeyError, ValueError):
            tz_name = "Asia/Shanghai"
            tz_info = ZoneInfo(tz_name)
        personal = {
            "assistant_name": str(settings.get("assistant_name") or "玄圃助手"),
            "user_title": str(settings.get("user_title") or ""),
            "style": str(settings.get("style") or "简洁、清晰"),
            "auto_execute_personal": auto_personal,
        }
        active_boards = await self._platform.store.task_board_store.list_active(owner, limit=5)
        trace_dispatches = await self._platform.dispatches.list_for_trace(owner, dispatch.trace_id)
        working_context: dict[str, Any] = {
            "task_boards": [board_view(b) for b in active_boards],
            "active_dispatches": [
                {
                    "dispatch_id": d.dispatch_id,
                    "artisan": d.artisan.package,
                    "entry": d.artisan.entry,
                    "state": d.state,
                }
                for d in trace_dispatches
                if d.active and d.dispatch_id != dispatch.dispatch_id
            ],
        }
        artisans_brief: list[dict[str, Any]] = []
        try:
            for a in await self._platform.artisans.available(who):
                artisans_brief.append({
                    "package": a.ref.package,
                    "entry": a.ref.entry,
                    "name": display_name_for(a.display_name, "zh-CN") or a.ref.package,
                    "entry_name": display_name_for(a.entry_display_name, "zh-CN") or a.ref.entry,
                    "description": a.description[:240],
                    "accepts_materials": a.host == "task",
                })
        except PlatformError:
            artisans_brief = []
        turn = ButlerTurn(who=who, request_id=f"wake-{event.event_id}", trace_id=dispatch.trace_id,
                          timezone=tz_name, wake=wake)
        now_iso = datetime.fromtimestamp(self._platform._now(), tz_info).isoformat()
        try:
            reply = await self._engines.run(
                turn,
                self._payload(
                    dispatch,
                    base,
                    wake,
                    corpus,
                    auto_personal=auto_personal,
                    now_iso=now_iso,
                    timezone=tz_name,
                    personal=personal,
                    working_context=working_context,
                    available_artisans=artisans_brief,
                ),
            )
        except (PlatformError, TurnTimeout) as exc:
            reason = exc.code if isinstance(exc, PlatformError) else "turn_timeout"
            logger.info("管家复核不可用或超时（%s）", reason)
            if turn.executed_actions:
                return base.model_copy(update={"executed_actions": list(turn.executed_actions)})
            return base
        return self._decide(base, wake, reply, executed_actions=turn.executed_actions)

    def _decide(self, base: WakeDecision, wake: WakeContext, reply: str, *,
                executed_actions: list[dict[str, object]] | None = None) -> WakeDecision:
        """把这一轮的登记折成决定；代答再核一次出处，同时保留已执行私域动作供一键撤回。"""
        review = reply.strip()[:REVIEW_MAX] or None
        extra_actions: dict[str, object] = (
            {"executed_actions": list(executed_actions)} if executed_actions else {}
        )
        if wake.answer is not None and wake.can_answer:
            answer, source = wake.answer
            verdict = check_proxy(wake.artisan_text, answer, source, wake.corpus)
            if verdict.allowed:
                return base.model_copy(update={"action": "forward", "answer": answer,
                                               "source": source, "review": review, **extra_actions})
            return base.model_copy(update={"action": "ask_user", "review": review,
                                           "question": wake.artisan_text[:2000] or None, **extra_actions})
        if wake.question is not None and wake.can_answer:
            return base.model_copy(update={"action": "ask_user", "question": wake.question,
                                           "review": review, **extra_actions})
        if wake.proxy_rejected and wake.can_answer:
            # 匠人在提问、管家又不能代答：原样转问员工，不能当作结果交付
            return base.model_copy(update={"action": "ask_user", "review": review,
                                           "question": wake.artisan_text[:2000] or None, **extra_actions})
        return base.model_copy(update={"review": review, **extra_actions})

    async def corpus(self, who: Principal, dispatch: DispatchRecord) -> dict[str, str]:
        """代答可用的出处原文：本人设置、本次请求原话与本人此前对这次派工的答复。"""
        p = self._platform
        settings = await p.workspace.settings(who)
        user = await p.identity.store.get_user(dispatch.tenant_id, dispatch.user_id)
        setting = "\n".join(str(settings.get(k, "")) for k in ("user_title", "assistant_name",
                                                                "style", "timezone"))
        if user is not None:
            setting += "\n" + user.display_name
        base = dispatch.request_id.rsplit(":d", 1)[0]
        original = await p.workspace.find_message(who, base + ":user")
        owner = TraceOwnerOf.of(dispatch)
        if original is None and base.startswith("wake-"):
            # 动态接力跳（wake-<event_id>:d1）回溯同 trace 最初由员工触发的根请求原话
            for prior in await p.dispatches.list_for_trace(owner, dispatch.trace_id):
                root_base = prior.request_id.rsplit(":d", 1)[0]
                if not root_base.startswith("wake-") and not root_base.startswith("grp:"):
                    original = await p.workspace.find_message(who, root_base + ":user")
                    if original is not None:
                        break
        said = [str(original["text"])] if original is not None else []
        for item in await p.store.wake_store.list_pending(owner, open_only=False,
                                                          dispatch_id=dispatch.dispatch_id):
            if (
                item.kind == "question"
                and item.answer_source is not None
                and item.answer_source.kind == "employee"
            ):
                said.append(item.answer or "")
        return {"setting": setting, "conversation": "\n".join(said)}

    async def _usage(self, owner: TraceOwner, dispatch: DispatchRecord) -> TraceUsage:
        """这条 trace 已跑的管家轮数与已结束执行的 token。"""
        return await trace_usage(self._platform, owner, dispatch.trace_id)

    @staticmethod
    def _payload(
        dispatch: DispatchRecord,
        base: WakeDecision,
        wake: WakeContext,
        corpus: dict[str, str],
        *,
        auto_personal: bool = True,
        now_iso: str = "",
        timezone: str = "Asia/Shanghai",
        personal: dict[str, Any] | None = None,
        working_context: dict[str, Any] | None = None,
        available_artisans: list[dict[str, Any]] | None = None,
    ) -> str:
        """被唤醒的一轮的输入：全部是数据（含活跃任务板、可用匠人名册与本人偏好，防跨轮失忆）。"""
        data: dict[str, Any] = {
            "purpose": "artisan_round_finished",
            "now": now_iso,
            "timezone": timezone,
            "artisan": dispatch.artisan.package,
            "instruction": dispatch.instruction,
            "artisan_reply": wake.artisan_text[:4000],
            "checks": base.checks,
            "passed": base.passed,
            "can_answer": wake.can_answer,
            "auto_execute_personal": auto_personal,
            "employee_said": corpus.get("conversation", "")[:4000],
        }
        if personal is not None:
            data["personal"] = personal
        if dispatch.group_id is not None:
            data["group_id"] = dispatch.group_id
        if working_context is not None:
            data["working_context"] = working_context
        if available_artisans is not None:
            data["available_artisans"] = available_artisans
        return json.dumps(data, ensure_ascii=False)


async def trace_usage(platform: Platform, owner: TraceOwner, trace_id: str) -> TraceUsage:
    """这条 trace 已跑的管家轮数与已结束执行的 token；trace 不存在时为零。"""
    try:
        view = await platform.store.trace_store.get(owner, trace_id)
    except NotFoundError:
        return TraceUsage()
    turns = sum(1 for s in view.spans if s.kind == "butler" and s.parent_span_id is None)
    tokens: int | None = 0
    for span in view.spans:
        if span.state not in TERMINAL_STATES or not span.attempts:
            continue
        if span.input_tokens is None or span.output_tokens is None:
            tokens = None
            break
        tokens = (tokens or 0) + span.input_tokens + span.output_tokens
    return TraceUsage(butler_turns=turns, tokens=tokens)


class TraceOwnerOf:
    """派工 → 归属。"""

    @staticmethod
    def of(dispatch: DispatchRecord) -> TraceOwner:
        """派工的主人。"""
        from server.kernel.telemetry.tracing.models import TraceOwner

        return TraceOwner(tenant_id=dispatch.tenant_id, user_id=dispatch.user_id)
