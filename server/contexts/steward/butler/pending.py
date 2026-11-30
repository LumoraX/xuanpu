"""待本人处理项与把答复转给匠人（R5-C2）。

- 员工答复问题：``POST /v1/assistant/pending/{id}/answer``（或下一句话被管家认出是答复）。
  答复原样转给匠人会话，问题项标为已答复，派工回到运行中。
- 审批类待处理项不经这里答复：员工在既有的待确认入口处理，对账器看到宿主继续后自动收尾。
- 转给匠人可能在发出后、记账前被中断：先把项标为 ``forwarding``，再发；重试时按消息里的
  编号查会话审计，已发过就只补记账，不重发。审计在发出后才写，两者之间被终止时仍可能
  重发一次（已知窗口，见架构文档）。
"""

from __future__ import annotations

import asyncio
import contextlib
from datetime import UTC, datetime
from typing import TYPE_CHECKING, Any

from server.contexts.steward.butler.approval_summary import (
    build_decision_resolutions,
    is_system_retry_only,
)
from server.contexts.steward.butler.models import FINISHED_STATES
from server.contexts.steward.butler.wake_bus import WakeSignal
from server.contexts.steward.butler.wake_models import AnswerSource
from server.contexts.workshop.work_tasks.decisions import ApprovalValue, ToolApprovalDecision
from server.kernel.errors import ConflictError, InvalidRequestError
from server.kernel.runtime.session_history import pending_requests
from server.kernel.runtime.sessions import Turn
from server.kernel.storage.controlplane.models import AuditQuery
from server.kernel.telemetry.tracing.models import TraceOwner

if TYPE_CHECKING:
    from collections.abc import Awaitable, Callable

    from server.contexts.steward.butler.wake_bus import WakeBus
    from server.contexts.steward.butler.wake_models import PendingItem
    from server.kernel.owner.tenancy import Principal
    from server.platform import Platform

    Ruler = Callable[[TraceOwner, PendingItem, str, str], Awaitable[None]]

ANSWER_MAX = 2000
_DECIDABLE_TASK_REASONS = frozenset({
    "permission",
    "tool_approval",
    "approval",
    "effect_gate",
})
_DECIDABLE_SESSION_REASONS = _DECIDABLE_TASK_REASONS | {"system_retry"}


def owner_of(who: Principal) -> TraceOwner:
    """员工身份 → 归属。"""
    if who.tenant_id is None or who.user_id is None:
        raise InvalidRequestError("需要员工身份")
    return TraceOwner(tenant_id=who.tenant_id, user_id=who.user_id)


def forward_text(item: PendingItem, answer: str, source: AnswerSource) -> str:
    """转给匠人的消息：带编号（用于查重）与出处。"""
    origin = {"employee": "员工本人答复", "setting": "管家据员工本人设置代答",
              "conversation": "管家据员工本次原话代答"}[source.kind]
    return f"〔{item.pending_id}〕{origin}：{answer}"


class PendingService:
    """待本人处理项的读取与答复。"""

    def __init__(
        self, platform: Platform, *, now: Callable[[], float], bus: WakeBus | None = None,
    ) -> None:
        """依赖由平台注入；给出 ``bus`` 时在答复轮次结束或裁决后发事件驱动唤醒信号。"""
        self._platform = platform
        self._now = now
        self._bus = bus
        self._drains: set[asyncio.Task[None]] = set()
        self._ruler: Ruler | None = None

    def _at(self) -> datetime:
        """当前时间（UTC）。"""
        return datetime.fromtimestamp(self._now(), UTC)

    async def list(self, who: Principal) -> tuple[PendingItem, ...]:
        """本人仍待处理的项。"""
        await self._platform.workspace.require_employee(who)
        items = await self._platform.store.wake_store.list_pending(owner_of(who))
        return tuple(i for i in items if i.kind != "proxied")

    async def answer(self, who: Principal, pending_id: str, text: str, request_id: str,
                     ) -> PendingItem:
        """员工答复一个问题项；同一请求标识重试回原结果，不同内容冲突。"""
        await self._platform.workspace.require_employee(who)
        answer = text.strip()
        if not answer or len(answer) > ANSWER_MAX:
            raise InvalidRequestError(f"答复须为 1–{ANSWER_MAX} 个字符")
        store = self._platform.store.wake_store
        item = await store.get_pending(owner_of(who), pending_id)
        if item.kind == "ruling":
            return await self._rule(who, item, answer, request_id)
        if item.answer_request_id is not None:
            if item.answer_request_id != request_id or item.answer != answer:
                raise ConflictError("这个问题已经答复过")
            if item.state == "answered":
                return item
        elif item.kind != "question":
            raise ConflictError("需要你审批的操作请在待确认里处理")
        elif item.state != "open":
            raise ConflictError("这个问题已不再等待答复")
        source = AnswerSource(kind="employee", quote=answer)
        return await self.forward(who, item, answer, source, request_id=request_id)

    async def decide(
        self,
        who: Principal,
        pending_id: str,
        *,
        approved: bool,
        request_id: str,
        reason: str = "",
    ) -> PendingItem:
        """本人直接批准或拒绝审批类待处理项，并将决议送回匠人会话或持久任务。"""
        await self._platform.workspace.require_employee(who)
        owner = owner_of(who)
        store = self._platform.store.wake_store
        item = await store.get_pending(owner, pending_id)
        if item.kind != "approval":
            raise ConflictError("该待处理项不是审批项，请按提问或裁决流程处理")
        label = (
            "已同意执行"
            if approved
            else (f"已拒绝：{reason.strip()}" if reason.strip() else "已拒绝")
        )[:ANSWER_MAX]
        if item.answer_request_id is not None:
            if item.answer_request_id != request_id or item.answer != label:
                raise ConflictError("这项审批已经处理过")
            if item.state == "resolved":
                return item
        elif item.state != "open":
            raise ConflictError("这项审批已处理完成")

        session_resolutions: dict[str, dict[str, Any]] | None = None
        task_decision: ToolApprovalDecision | None = None
        aborted_system_retry = False
        if item.host == "session":
            reqs = await pending_requests(self._platform.store, who.require_tenant(), item.host_ref)
            if not reqs:
                if item.state != "forwarding":
                    raise ConflictError("该审批请求已过期或已被处理")
                if not approved:
                    # 幂等重试中止 system_retry 时，挂起已被首次 resume(abort) 清除，需核对审计保留中止路径
                    resolved_audits = await self._platform.store.query_audit(
                        who.require_tenant(),
                        AuditQuery(
                            session_id=item.host_ref,
                            source="engine",
                            kind="suspension_resolved",
                            limit=50,
                        ),
                    )
                    if resolved_audits and resolved_audits[-1].data.get("aborted") is True:
                        aborted_system_retry = True
            else:
                unsupported = [
                    str(req.get("reason") or "")
                    for req in reqs
                    if isinstance(req, dict) and str(req.get("reason") or "") not in _DECIDABLE_SESSION_REASONS
                ]
                if unsupported:
                    raise ConflictError("该挂起项需要表单补充或人工核实，请在工作台待确认里处理")
                session_resolutions = build_decision_resolutions(reqs, approved=approved, reason=reason)
                if not session_resolutions:
                    raise ConflictError("当前没有可处理的审批请求")
                aborted_system_retry = is_system_retry_only(reqs) and not approved
        elif item.host == "task":
            task = await self._platform.work_tasks.store.get(who, item.host_ref)
            already_delivered = item.state == "forwarding" and (
                task.status != "waiting_user" or request_id in task.decision_fingerprints
            )
            if not already_delivered:
                if task.status != "waiting_user":
                    raise ConflictError("任务当前不等待该决定，请重新读取")
                unsupported = [
                    str(req.get("reason") or "")
                    for req in task.pending
                    if isinstance(req, dict) and str(req.get("reason") or "") not in _DECIDABLE_TASK_REASONS
                ]
                if unsupported:
                    raise ConflictError("该挂起项需要表单补充或人工核实，请在工作台待确认里处理")
                decisions = {
                    str(req["request_id"]): ApprovalValue(granted=approved, reason=reason.strip()[:300])
                    for req in task.pending
                    if isinstance(req, dict) and isinstance(req.get("request_id"), str) and req["request_id"]
                }
                if not decisions:
                    raise ConflictError("该任务等待办公行动项确认，请在工作台待确认里处理")
                task_decision = ToolApprovalDecision(
                    kind="tool_approval",
                    request_id=request_id,
                    state_version=task.state_version,
                    decisions=decisions,
                )

        if item.state != "forwarding":
            item = await store.update_pending(
                owner,
                item.pending_id,
                expected_version=item.version,
                at=self._at(),
                state="forwarding",
                answer=label,
                answer_source=AnswerSource(kind="employee", quote=label),
                answer_request_id=request_id,
            )

        if session_resolutions:
            result = await self._platform.sessions.resume(who, item.host_ref, session_resolutions)
            if isinstance(result, Turn):
                self.drain_turn(result, item.tenant_id, item.dispatch_id)
        elif task_decision is not None:
            await self._platform.work_tasks.decide(who, item.host_ref, task_decision)

        if aborted_system_retry:
            await self._abort_dispatch(who, owner, item)
        else:
            await self._resume_dispatch(owner, item.dispatch_id)
        return await store.update_pending(
            owner,
            item.pending_id,
            expected_version=item.version,
            at=self._at(),
            state="resolved",
        )

    async def _abort_dispatch(self, who: Principal, owner: TraceOwner, item: PendingItem) -> None:
        """手动中止 system_retry 后显式结算派工（内核对 aborted 不写 turn_text）。"""
        dispatches = self._platform.dispatches
        record = await dispatches.get(owner, item.dispatch_id)
        if record.state not in FINISHED_STATES and record.state != "delivered":
            record = await dispatches.update(
                owner,
                item.dispatch_id,
                expected_version=record.version,
                to="cancelled",
                at=self._at(),
                end_reason="system_retry_abort",
            )
        if record.group_id is not None:
            if self._bus is not None:
                await self._bus.publish(
                    WakeSignal(tenant_id=owner.tenant_id, kind="group", target_id=record.group_id),
                )
            return
        if record.state in FINISHED_STATES:
            name = record.artisan.display_name or record.artisan.package
            await self._platform.workspace.append_message(
                who,
                "assistant",
                f"已按你的决定中止「{name}」的异常重试任务。",
                f"butler:{item.pending_id}:abort",
                metadata={"butler": {"trace_id": record.trace_id, "dispatch_id": record.dispatch_id, "event": "deliver"}},
            )
            await dispatches.update(
                owner,
                item.dispatch_id,
                expected_version=record.version,
                to="delivered",
                at=self._at(),
            )

    def bind_ruling(self, ruler: Ruler) -> None:
        """装配时接上编组裁决（编组执行器晚于本对象构造）。"""
        self._ruler = ruler

    async def _rule(self, who: Principal, item: PendingItem, answer: str, request_id: str,
                    ) -> PendingItem:
        """会诊裁决：先记进编组（幂等），再把裁决项标为已答复；不转给任何匠人。"""
        if self._ruler is None:
            raise RuntimeError("会诊裁决需要编组执行器")
        if item.state not in ("open", "answered"):
            raise ConflictError("这项裁决已不再需要")
        owner = owner_of(who)
        await self._ruler(owner, item, answer, request_id)
        if item.state == "answered":
            return item
        updated = await self._platform.store.wake_store.update_pending(
            owner, item.pending_id, expected_version=item.version, at=self._at(),
            state="answered", answer=answer, answer_source=AnswerSource(kind="employee", quote=answer),
            answer_request_id=request_id)
        if self._bus is not None:
            dispatch = await self._platform.dispatches.get(owner, item.dispatch_id)
            if dispatch.group_id is not None:
                await self._bus.publish(WakeSignal(
                    tenant_id=owner.tenant_id, kind="group", target_id=dispatch.group_id))
        return updated

    async def forward(self, who: Principal, item: PendingItem, answer: str, source: AnswerSource,
                      *, request_id: str) -> PendingItem:
        """把答复转给匠人会话，派工回到运行中；可安全重试。"""
        store = self._platform.store.wake_store
        owner = owner_of(who)
        if item.state != "forwarding":
            item = await store.update_pending(
                owner, item.pending_id, expected_version=item.version, at=self._at(),
                state="forwarding", answer=answer, answer_source=source,
                answer_request_id=request_id)
        message = forward_text(item, answer, source)
        if not await self._already_sent(who.require_tenant(), item):
            started = await self._platform.sessions.send_message(who, item.host_ref, message)
            self._drain(started, item)
        await self._resume_dispatch(owner, item.dispatch_id)
        return await store.update_pending(owner, item.pending_id, expected_version=item.version,
                                          at=self._at(), state="answered")

    async def _already_sent(self, tenant: str, item: PendingItem) -> bool:
        """会话审计里是否已有带这个编号的消息。"""
        records = await self._platform.store.query_audit(
            tenant, AuditQuery(session_id=item.host_ref, kind="message_sent", limit=1000))
        marker = f"〔{item.pending_id}〕"
        return any(str(r.data.get("text", "")).startswith(marker) for r in records)

    async def _resume_dispatch(self, owner: TraceOwner, dispatch_id: str) -> None:
        """派工从 asking 回到 running；已在运行中不动。"""
        dispatches = self._platform.dispatches
        record = await dispatches.get(owner, dispatch_id)
        if record.state == "asking":
            await dispatches.update(owner, dispatch_id, expected_version=record.version,
                                    to="running", at=self._at())

    async def resolve_for_dispatch(self, owner: TraceOwner, dispatch_id: str, *,
                                   kinds: tuple[str, ...]) -> None:
        """宿主已继续或已结束：把这次派工仍开着的指定类别项标为已解决。"""
        store = self._platform.store.wake_store
        for item in await store.list_pending(owner, dispatch_id=dispatch_id):
            if item.kind in kinds and item.state == "open":
                await store.update_pending(owner, item.pending_id, expected_version=item.version,
                                           at=self._at(), state="resolved")

    def drain_turn(self, started: Turn, tenant_id: str, dispatch_id: str) -> None:
        """读完匠人这一轮的事件流并在审计落盘后立即发射唤醒信号。"""
        async def consume() -> None:
            """逐条消费并在终态落盘后通知唤醒总线。"""
            async for _ in started.stream.events():
                pass
            if self._bus is not None:
                await self._bus.publish(WakeSignal(
                    tenant_id=tenant_id, kind="dispatch", target_id=dispatch_id))

        task = asyncio.ensure_future(consume())
        self._drains.add(task)
        task.add_done_callback(self._drains.discard)

    def _drain(self, started: Turn, item: PendingItem) -> None:
        """为答复转发的轮次启动后台消费。"""
        self.drain_turn(started, item.tenant_id, item.dispatch_id)

    async def close(self) -> None:
        """取消仍在读的后台轮次。"""
        tasks = tuple(self._drains)
        for task in tasks:
            task.cancel()
        for task in tasks:
            with contextlib.suppress(asyncio.CancelledError):
                await task


def view(
    item: PendingItem, *, approval_details: list[dict[str, Any]] | None = None,
) -> dict[str, Any]:
    """接口视图：不回显租户与员工标识；审批项可附带结构化待确认操作详情。"""
    data: dict[str, Any] = {
        "pending_id": item.pending_id, "dispatch_id": item.dispatch_id, "kind": item.kind,
        "question": item.question, "host": item.host, "host_ref": item.host_ref,
        "state": item.state, "answer": item.answer, "version": item.version,
        "created_at": item.created_at.isoformat(), "updated_at": item.updated_at.isoformat(),
    }
    if approval_details is not None:
        data["approval_details"] = approval_details
    return data
