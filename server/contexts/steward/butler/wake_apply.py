"""按唤醒决定执行副作用（R5-C2）。每一步都可安全重做：

- 给员工的消息按 ``butler:<事件>:<用途>`` 写进主对话（同一请求标识只写一次）。
- 待处理项按 ``(派工, source_key)`` 去重；代答转发按编号查重。
- 派工状态只在允许的方向上推进，已到的状态不再推。
"""

from __future__ import annotations

import json
import logging
import re
from datetime import UTC, datetime
from typing import TYPE_CHECKING, Any, Literal

from server.contexts.steward.butler.approval_summary import (
    build_retry_resolutions,
    is_system_retry_only,
)
from server.contexts.steward.butler.models import FINISHED_STATES
from server.contexts.steward.butler.pending import owner_of
from server.contexts.steward.butler.wake_models import PendingItem
from server.kernel.errors import PlatformError
from server.kernel.ids import new_id
from server.kernel.runtime.session_history import pending_suspension
from server.kernel.runtime.sessions import Turn

logger = logging.getLogger(__name__)

if TYPE_CHECKING:
    from collections.abc import Callable

    from server.contexts.steward.butler.groups.runner import GroupRunner
    from server.contexts.steward.butler.models import DispatchRecord, DispatchState
    from server.contexts.steward.butler.pending import PendingService
    from server.contexts.steward.butler.wake_models import ButlerEvent, WakeDecision
    from server.kernel.owner.tenancy import Principal
    from server.kernel.telemetry.tracing.models import TraceOwner
    from server.platform import Platform

CHECK_LABELS = {
    "terminal": "匠人还没有真正结束", "succeeded": "匠人报告失败或被停止",
    "outputs": "声明的成果缺失或读不出", "no_pending": "还有待确认的操作",
    "no_unknown": "有操作的外部结果未知，需要人工核实",
}
REVIEW_LABEL = "辅助判断"
EXCERPT = 1500


class WakeEffects:
    """唤醒决定的执行者。"""

    def __init__(self, platform: Platform, pending: PendingService, *,
                 now: Callable[[], float], groups: GroupRunner | None = None) -> None:
        """依赖由平台注入；``groups`` 为 None 时不处理编组成员（只用于不含编组的装配）。"""
        self._platform = platform
        self._pending = pending
        self._now = now
        self._groups = groups

    def _at(self) -> datetime:
        """当前时间（UTC）。"""
        return datetime.fromtimestamp(self._now(), UTC)

    @staticmethod
    def owner(who: Principal) -> TraceOwner:
        """员工身份 → 归属。"""
        return owner_of(who)

    async def apply(self, who: Principal, event: ButlerEvent, dispatch: DispatchRecord,
                    decision: WakeDecision) -> None:
        """按决定执行。"""
        if decision.action == "auto_retry" and decision.end_reason == "already_settled":
            # 过期/跨轮旧事件严格空操作，绝不能误核销新轮次仍打开的审批项
            return
        owner = owner_of(who)
        if decision.action != "await_approval":
            # 宿主已经继续或结束：此前等审批的项随之解决
            await self._pending.resolve_for_dispatch(owner, dispatch.dispatch_id, kinds=("approval",))
        if decision.action == "deliver":
            await self._deliver(who, event, dispatch, decision)
        elif decision.action == "forward":
            await self._forward(who, event, dispatch, decision)
        elif decision.action == "ask_user":
            await self._ask(who, event, dispatch, decision)
        elif decision.action == "auto_retry":
            await self._auto_retry(who, event, dispatch, decision)
        else:
            await self._await_approval(who, event, dispatch, decision)

    async def _deliver(self, who: Principal, event: ButlerEvent, dispatch: DispatchRecord,
                       decision: WakeDecision) -> None:
        """验收结论 → 派工终态 → 交付消息 → delivered。"""
        owner = owner_of(who)
        await self._pending.resolve_for_dispatch(owner, dispatch.dispatch_id, kinds=("question",))
        final: DispatchState = decision.final_state or "failed"
        if dispatch.group_id is not None:
            # 编组成员不单独交付：登记验收结论与摘要，再推进到终态，由编组收口时统一汇总
            if self._groups is None:
                raise RuntimeError("编组成员的唤醒需要编组执行器")
            await self._groups.record_result(owner, dispatch, passed=decision.passed,
                                             summary=decision.artisan_text)
            await self._move(owner, dispatch.dispatch_id, final, end_reason=decision.end_reason)
            return
        await self._move(owner, dispatch.dispatch_id, final, end_reason=decision.end_reason)
        route_meta: dict[str, Any] | None = None
        if decision.executed_actions:
            route_meta = {
                "request_id": f"butler:{event.event_id}:deliver",
                "executed_actions": list(decision.executed_actions),
            }
        await self._message(who, event, "deliver", _delivery_text(dispatch, decision), dispatch,
                            {"passed": decision.passed, "checks": decision.checks,
                             "review_label": REVIEW_LABEL if decision.review else None},
                            route=route_meta)
        await self._move(owner, dispatch.dispatch_id, "delivered")

    async def _forward(self, who: Principal, event: ButlerEvent, dispatch: DispatchRecord,
                       decision: WakeDecision) -> None:
        """代答：登记带出处的代答记录，转给匠人，并告诉员工答了什么、依据什么。"""
        assert decision.answer is not None and decision.source is not None
        item = await self._open_item(dispatch, f"proxy:{event.event_id}", "proxied",
                                     decision.artisan_text or "匠人提问")
        if item.state != "answered":
            await self._pending.forward(who, item, decision.answer, decision.source,
                                        request_id=f"butler:{event.event_id}:proxy")
        route_meta: dict[str, Any] | None = None
        if decision.executed_actions:
            route_meta = {
                "request_id": f"butler:{event.event_id}:proxy",
                "executed_actions": list(decision.executed_actions),
            }
        text = (f"「{_name(dispatch)}」问：{_excerpt(decision.artisan_text)}\n"
                f"我已按你说过的原话代为答复：{decision.answer}（出处：{_source(decision)}）。")
        await self._message(who, event, "proxy", text, dispatch,
                            {"source": decision.source.model_dump()}, route=route_meta)

    async def _ask(self, who: Principal, event: ButlerEvent, dispatch: DispatchRecord,
                   decision: WakeDecision) -> None:
        """转问员工：建问题项，派工进入 asking，在对话里提问。"""
        question = decision.question or _excerpt(decision.artisan_text) or "匠人需要你补充信息。"
        item = await self._open_item(dispatch, f"ask:{event.event_id}", "question", question)
        await self._move(owner_of(who), dispatch.dispatch_id, "asking")
        route_meta: dict[str, Any] | None = None
        if decision.executed_actions:
            route_meta = {
                "request_id": f"butler:{event.event_id}:ask",
                "executed_actions": list(decision.executed_actions),
            }
        await self._message(who, event, "ask", f"「{_name(dispatch)}」需要你回答：{question}",
                            dispatch, {"pending_id": item.pending_id}, route=route_meta)

    async def _auto_retry(
        self, who: Principal, event: ButlerEvent, dispatch: DispatchRecord, decision: WakeDecision,
    ) -> None:
        """平台自动处理内核 ``system_retry``：重试上限内自动续跑，超限则中止并干净结算派工。"""
        if decision.end_reason == "already_settled":
            return
        if dispatch.host != "session" or dispatch.host_ref is None:
            return
        suspension = await pending_suspension(
            self._platform.store, dispatch.tenant_id, dispatch.host_ref,
        )
        aborting = decision.end_reason == "system_retry_abort"
        if is_system_retry_only(suspension.requests):
            action: Literal["retry", "abort"] = "abort" if aborting else "retry"
            resolutions = build_retry_resolutions(suspension.requests, action=action)
            if resolutions:
                logger.info("派工 %s 命中内核 system_retry，平台自动执行 %s", dispatch.dispatch_id, action)
                try:
                    result = await self._platform.sessions.resume(who, dispatch.host_ref, resolutions)
                    if isinstance(result, Turn):
                        self._pending.drain_turn(result, dispatch.tenant_id, dispatch.dispatch_id)
                except PlatformError:
                    if not aborting:
                        raise
                    logger.warning("派工 %s 自动中止 system_retry 时会话已无需恢复", dispatch.dispatch_id)
        if not aborting:
            return
        # 内核对 aborted 挂起不写 turn_text，必须在此显式结算派工并通知员工/编组，避免永久停留在 running
        owner = owner_of(who)
        await self._pending.resolve_for_dispatch(owner, dispatch.dispatch_id, kinds=("question", "approval"))
        reason_text = "上游模型服务持续异常，多次自动重试后已中止。"
        if dispatch.group_id is not None:
            if self._groups is None:
                raise RuntimeError("编组成员的唤醒需要编组执行器")
            await self._groups.record_result(owner, dispatch, passed=False, summary=reason_text)
            await self._move(owner, dispatch.dispatch_id, "failed", end_reason="system_retry_abort")
            return
        await self._move(owner, dispatch.dispatch_id, "failed", end_reason="system_retry_abort")
        await self._message(
            who,
            event,
            "deliver",
            f"「{_name(dispatch)}」遇到上游模型服务持续异常，多次自动重试后已中止。请稍后重试或换一种方式处理。",
            dispatch,
            {"passed": False, "end_reason": "system_retry_abort"},
        )
        await self._move(owner, dispatch.dispatch_id, "delivered")

    async def _await_approval(self, who: Principal, event: ButlerEvent, dispatch: DispatchRecord,
                              decision: WakeDecision) -> None:
        """宿主等本人审批：建审批项（不代答），派工进入 asking，并展示具体待确认操作。"""
        question = decision.question or f"「{_name(dispatch)}」有一项操作需要你确认，请在待确认里处理。"
        item = await self._open_item(dispatch, f"approval:{event.key}", "approval", question)
        await self._move(owner_of(who), dispatch.dispatch_id, "asking")
        await self._message(who, event, "approval", question, dispatch,
                            {"pending_id": item.pending_id})

    async def _open_item(self, dispatch: DispatchRecord, key: str, kind: str, question: str,
                         ) -> PendingItem:
        """按键幂等地建待处理项。"""
        assert dispatch.host_ref is not None
        now = self._at()
        item, _ = await self._platform.store.wake_store.open_pending(PendingItem(
            pending_id=new_id("pnd"), tenant_id=dispatch.tenant_id, user_id=dispatch.user_id,
            dispatch_id=dispatch.dispatch_id, source_key=key, kind=kind,  # type: ignore[arg-type]
            question=question[:2000], host=dispatch.host, host_ref=dispatch.host_ref,
            created_at=now, updated_at=now))
        return item

    async def _move(self, owner: TraceOwner, dispatch_id: str, to: DispatchState, *,
                    end_reason: str | None = None) -> None:
        """派工推进到目标状态；已在该状态或已越过时不动。"""
        store = self._platform.dispatches
        current = await store.get(owner, dispatch_id)
        if current.state == to or current.state == "delivered":
            return
        if to == "asking" and current.state != "running":
            return
        if to in FINISHED_STATES and current.state in FINISHED_STATES:
            return
        await store.update(owner, dispatch_id, expected_version=current.version, to=to,
                           at=self._at(), end_reason=end_reason)

    async def _message(self, who: Principal, event: ButlerEvent, purpose: str, text: str,
                       dispatch: DispatchRecord, extra: dict[str, Any], *,
                       route: dict[str, Any] | None = None) -> None:
        """写进员工主对话；同一事件同一用途只写一次。"""
        metadata: dict[str, Any] = {
            "butler": {"trace_id": dispatch.trace_id, "dispatch_id": dispatch.dispatch_id,
                       "event": purpose, **extra}
        }
        if route is not None:
            metadata["route"] = route
        await self._platform.workspace.append_message(
            who, "assistant", text, f"butler:{event.event_id}:{purpose}",
            metadata=metadata)


def _name(dispatch: DispatchRecord) -> str:
    """给员工看的匠人名：业务包声明的显示名，没有就用包名。"""
    return dispatch.artisan.display_name or dispatch.artisan.package


_FENCED_JSON_RE = re.compile(r"```(?:json)?\s*(\{[\s\S]*?\})\s*```", re.IGNORECASE)


def _strip_leading_json_objects(text: str) -> str:
    """去掉匠人误透出在开头或行间的原始 JSON 对象，仅保留面向终端用户的自然语言。"""
    cleaned = _FENCED_JSON_RE.sub(r"\1", text).strip()
    decoder = json.JSONDecoder()
    parts: list[str] = []
    idx = 0
    length = len(cleaned)
    while idx < length:
        brace = cleaned.find("{", idx)
        if brace < 0:
            parts.append(cleaned[idx:])
            break
        parts.append(cleaned[idx:brace])
        try:
            obj, end = decoder.raw_decode(cleaned, brace)
        except json.JSONDecodeError:
            parts.append("{")
            idx = brace + 1
            continue
        if isinstance(obj, dict):
            # 若整段仅有 JSON 没有后续说明，提取其中的自然语言字段；否则丢弃原始 JSON 诊断块
            rest = cleaned[end:].strip()
            before = "".join(parts).strip()
            if not before and not rest:
                picked = [
                    str(obj[k]).strip()
                    for k in ("message", "summary", "answer", "reason")
                    if isinstance(obj.get(k), str) and str(obj[k]).strip()
                ]
                if picked:
                    parts.append("；".join(dict.fromkeys(picked)))
            idx = end
        else:
            parts.append(cleaned[brace:end])
            idx = end
    out = "".join(parts).strip()
    return re.sub(r"\n{3,}", "\n\n", out)


def _excerpt(text: str | None) -> str:
    """匠人回复摘录（过滤原始 JSON，确保终端用户看到的是自然语言）。"""
    if not text:
        return ""
    cleaned = _strip_leading_json_objects(text) or text.strip()
    return cleaned if len(cleaned) <= EXCERPT else cleaned[:EXCERPT] + "…"


def _source(decision: WakeDecision) -> str:
    """出处说明。"""
    assert decision.source is not None
    label = {"setting": "你的设置", "conversation": "你本次说的话", "employee": "你的答复"}
    return f"{label[decision.source.kind]}「{decision.source.quote}」"


def _delivery_text(dispatch: DispatchRecord, decision: WakeDecision) -> str:
    """交付消息：确定性结论在前，模型复核单列并标「辅助判断」。"""
    if decision.passed:
        head = f"「{_name(dispatch)}」已完成，结果如下：\n{_excerpt(decision.artisan_text)}"
    elif decision.final_state == "cancelled":
        head = f"「{_name(dispatch)}」已停止，没有完成这项工作。"
    else:
        failed = [CHECK_LABELS[c] for c, ok in decision.checks.items() if not ok]
        head = (f"「{_name(dispatch)}」的结果没有通过验收：{'；'.join(failed)}。"
                "可以重试、换一位匠人或补充材料后再交给我；我不会自动重跑。")
        if decision.artisan_text:
            head += f"\n匠人的原话：{_excerpt(decision.artisan_text)}"
    if decision.review:
        head += f"\n\n{REVIEW_LABEL}（仅供参考，不改变上面的结论）：{decision.review}"
    return head
