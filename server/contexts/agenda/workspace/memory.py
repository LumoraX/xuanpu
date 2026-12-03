"""用于本机的个人工作台内存事务后端。"""

from __future__ import annotations

import asyncio
from contextlib import AsyncExitStack, asynccontextmanager
from copy import deepcopy
from typing import TYPE_CHECKING, Any

from server.contexts.agenda.reminders.notification_state import (
    native_notification_current,
    proactive_notification_current,
)
from server.contexts.agenda.workspace.material_events import (
    MaterialEvent,
    MaterialRow,
    input_file,
    new_material_events,
    personal_message,
)
from server.contexts.agenda.workspace.models import WorkspaceState
from server.contexts.agenda.workspace.notifications import (
    validate_notifications,
    validate_proactive,
)
from server.contexts.agenda.workspace.reminders import synchronize_reminder_followups
from server.contexts.agenda.workspace.rules import close_proactive, ensure_todo_progress
from server.contexts.workshop.work_tasks.activity import ActivityConfig
from server.kernel.errors import ConflictError

if TYPE_CHECKING:
    from collections.abc import AsyncIterator, Awaitable, Callable

    from server.contexts.agenda.reminders.models import NotificationRecord, ReminderRecord
    from server.contexts.agenda.workspace.material_events import MaterialWindow
    from server.kernel.storage.controlplane.models import AuditRecord


class InMemoryWorkspaceStore:
    """按员工加锁，私有副本验证后一次提交。"""

    async def material_page(self, tenant: str, user: str, window: MaterialWindow) -> list[MaterialRow]:
        """按已提交的事件查当前本人、活动且未清空的正本。"""
        owner = (tenant, user)
        state = self._states.get(owner)
        if state is None:
            return []
        events = sorted(self._materials.get(owner, {}).values(), key=lambda event: event.cursor, reverse=True)
        floor = int(state.settings.get("_chat_cleared_after_id", 0))
        result: list[MaterialRow] = []
        for event in events:
            if not window.start <= event.created_at < window.end or event.cursor >= window.before:
                continue
            if event.message_id is not None:
                if event.message_id <= floor:
                    continue
                message = state.messages[event.message_id - 1]
                if not personal_message(message):
                    continue
                record = message
            else:
                item = state.items.get(event.file_id or "")
                if item is None or item["trashed_at"] is not None or not input_file(item):
                    continue
                record = item
            result.append(MaterialRow(event, deepcopy(record)))
            if len(result) >= window.limit:
                break
        return result

    async def material_message(self, tenant: str, user: str, message_id: int) -> dict[str, Any] | None:
        """与投影视图使用同一清空和共享来源规则。"""
        state = self._states.get((tenant, user))
        if state is None or not int(state.settings.get("_chat_cleared_after_id", 0)) < message_id <= len(state.messages):
            return None
        message = state.messages[message_id - 1]
        return deepcopy(message) if personal_message(message) else None

    async def material_attachments(self, tenant: str, user: str, file_ids: set[str]) -> dict[str, dict[str, Any]]:
        """仅返回此人当前有权限访问的附件。"""
        state = self._states.get((tenant, user))
        if state is None:
            return {}
        return {
            file_id: deepcopy(item)
            for file_id in file_ids
            if (item := state.items.get(file_id)) is not None and item["trashed_at"] is None and input_file(item)
        }

    async def file_source(self, tenant: str, user: str, item_id: str, revision: int) -> tuple[dict[str, Any], dict[str, Any]] | None:
        """同步复制已提交元数据，不嵌套另一份员工写事务。"""
        state = self._states.get((tenant, user))
        if state is None:
            return None
        item = state.items.get(item_id)
        version = next((r for r in state.versions.get(item_id, []) if r['revision'] == revision), None)
        return (deepcopy(item), deepcopy(version)) if item is not None and version is not None else None

    async def file_answer_records(self, tenant: str, user: str, file_id: str, prefix: str) -> list[dict[str, Any]]:
        """只复制该员工的文件问答回执。"""
        state = self._states.get((tenant, user))
        if state is None:
            return []
        return [
            deepcopy(row["result"]) for key, row in state.requests.items()
            if key.startswith(prefix) and row["result"].get("file_answer_source", {}).get("file_id") == file_id
        ]

    async def delivery_records(
        self, tenant: str, user: str, prefix: str, source: dict[str, Any] | None, *,
        limit: int, before: tuple[float, str] | None,
    ) -> list[dict[str, Any]]:
        """从已提交的请求中筛选本人整理作业，不读取其他员工。"""
        state = self._states.get((tenant, user))
        if state is None:
            return []
        found = []
        for key, row in state.requests.items():
            detail = row["result"].get("butler_delivery_source")
            if not key.startswith(prefix) or detail is None:
                continue
            order = detail["created_at"], detail["id"]
            if before is not None and order >= before:
                continue
            if source is not None and not any(
                all(entry.get(k) == v for k, v in source.items()) for entry in detail["sources"]
            ):
                continue
            found.append((order, row["result"]))
        return [deepcopy(result) for _, result in sorted(found, key=lambda pair: pair[0], reverse=True)[:limit]]

    def __init__(self, audit: Callable[[list[AuditRecord]], None]) -> None:
        """注入同步批量审计，在提交前记录。"""
        self._audit = audit
        self._activity_config = ActivityConfig()
        self._states: dict[tuple[str, str], WorkspaceState] = {}
        self._materials: dict[tuple[str, str], dict[str, MaterialEvent]] = {}
        self._epochs: dict[tuple[str, str], int] = {}
        self._locks: dict[tuple[str, str], asyncio.Lock] = {}
        self._tenant_locks: dict[str, asyncio.Lock] = {}
        self._execution_lock = asyncio.Lock()
        self._task_usage: Callable[[str, str, WorkspaceState, WorkspaceState], Callable[[], None]] | None = None
        self._notification_sink: (
            Callable[[str, str, WorkspaceState, WorkspaceState], Callable[[], None]] | None
        ) = None

    def holds_tenant(self, tenant_id: str) -> bool:
        """本存储里还有没有这个租户的数据（身份存储删员工前据此拒绝，对应 Postgres 的外键）。"""
        return (any(k[0] == tenant_id for k in self._states)
                or any(k[0] == tenant_id for k in self._epochs))

    async def erase_tenant(self, tenant_id: str) -> None:
        """删掉一个租户在本存储里的全部数据（注销影子租户时由内存控制面调用）。"""
        for key1 in [k for k in self._states if k[0] == tenant_id]:
            del self._states[key1]
        for key2 in [k for k in self._epochs if k[0] == tenant_id]:
            del self._epochs[key2]
        for key3 in [k for k in self._locks if k[0] == tenant_id]:
            del self._locks[key3]
        self._tenant_locks.pop(tenant_id, None)

    def bind_task_usage(self, sink: Callable[[str, str, WorkspaceState, WorkspaceState], Callable[[], None]]) -> None:
        """任务账本与原有用量同时原子提交。"""
        self._task_usage = sink

    def disable_user(self, tenant: str, user: str, now: float) -> None:
        """身份停用同步关闭旧关注，并使已打开的事务快照失效。"""
        owner = tenant, user
        self._epochs[owner] = self._epochs.get(owner, 0) + 1
        state = self._states.get(owner)
        if state is not None:
            for item_id in state.items:
                close_proactive(state, item_id, now)
            for record in state.followups.values():
                if record.get("status") not in ("resolved", "dismissed"):
                    record.update(
                        status="resolved",
                        handled_at=now,
                        updated_at=now,
                        lease_until=0,
                        claim_token=None,
                    )
            # 身份停用由提醒存储在同一执行片段内取消全部提醒，无须留下事务队列。
            state.pending_reminder_cancellations = []

    def proactive_reminder_settings(
        self,
        tenant: str,
        user: str,
        reminder_id: str,
    ) -> dict[str, Any] | None:
        """员工锁内同步读取本人跟进关联与偏好，不让出原生提醒提交区间。"""
        state = self._states.get((tenant, user))
        if state is None or not any(
            record.get("reminder_id") == reminder_id for record in state.followups.values()
        ):
            return None
        return deepcopy(state.settings)

    def notification_current(
        self, notification: NotificationRecord, reminder_status: str | None
    ) -> bool:
        """同步读取本人业务来源，通知认领与工作区提交之间不让出执行权。"""
        state = self._states.get((notification.tenant_id, notification.user_id), WorkspaceState())
        if notification.source == "reminder":
            sources = [
                (record, state.items.get(record.get("item_id", "")))
                for record in state.followups.values()
                if record.get("reminder_id") == notification.reminder_id
            ]
            return native_notification_current(notification, reminder_status, sources)
        if notification.source=='work_task':
            from server.contexts.workshop.work_tasks.activity import current

            task_identifier=notification.work_task_id or ''
            return current(state.work_tasks.get(task_identifier),state.task_dispatch.get(task_identifier,{}),notification.notification_key)
        if notification.source=='task_definition':
            record=state.task_definitions.get(notification.task_definition_id or '')
            return record is not None and not record['enabled']
        if notification.source not in ("proactive_check", "proactive_followup"):
            return False
        records = state.checks if notification.source == "proactive_check" else state.followups
        identifier = (
            notification.proactive_check_id
            if notification.source == "proactive_check"
            else notification.proactive_followup_id
        )
        record = records.get(identifier or "")
        item = state.items.get(record.get("item_id", "")) if record else None
        return proactive_notification_current(notification, record, item)

    def prepare_reminder_change(
        self,
        reminder: ReminderRecord,
        now: float,
        *,
        cancelled: bool,
    ) -> tuple[list[str], Callable[[], None]]:
        """员工锁内准备跟进同步，提醒审计成功后才无让出提交工作区副本。"""
        owner = reminder.tenant_id, reminder.user_id
        state = deepcopy(self._states.get(owner, WorkspaceState()))
        identifiers = synchronize_reminder_followups(
            state.followups, reminder, now, cancelled=cancelled
        )

        def commit() -> None:
            """全部校验和提醒审计成功之后才替换关联跟进计划。"""
            if identifiers:
                self._states[owner] = state

        return identifiers, commit

    def employee_lock(self, tenant: str, user: str) -> asyncio.Lock:
        """提醒和工作区共用员工锁，分配通知游标后直到提交不释放。"""
        return self._locks.setdefault((tenant, user), asyncio.Lock())

    def bind_notifications(
        self,
        sink: Callable[[str, str, WorkspaceState, WorkspaceState], Callable[[], None]],
    ) -> None:
        """绑定先准备后同步提交的统一通知存储。"""
        self._notification_sink = sink

    def configure_activity(self, config: ActivityConfig) -> None:
        """注入服务端工作动态灰度，员工请求不能改变此配置。"""
        self._activity_config = config

    async def trigger_backlog(self) -> dict[str, int | float | None]:
        """只统计已提交投递；不做TTL清理或改变去重墓碑。"""
        times = [state.task_domain_events[d['event_id']]['occurred_at'] for state in self._states.values()
                 for d in state.task_event_deliveries.values() if d['status'] != 'settled']
        return {'unsettled': len(times), 'oldest_at': min(times) if times else None}

    async def trigger_candidates(self,kind: str, *, after: tuple[str,str,str] | None=None,limit: int=100,now: float) -> list[tuple[str,str,str]]:
        """内存与PG同样只返回有界已提交候选。"""
        from server.contexts.agenda.task_triggers.memory import candidates

        return candidates(self._states,kind,after=after,limit=limit,now=now)

    async def trigger_occurrences(self,tenant: str,user: str,identifier: str, *, after: str | None=None,limit: int=100) -> list[dict[str,Any]]:
        """只返回本员工已提交发生记录的独立副本。"""
        state=self._states.get((tenant,user),WorkspaceState())
        return deepcopy([value for key,value in sorted(state.task_occurrences.items()) if value['definition_id']==identifier
                         and (after is None or key>after)][:limit])

    async def durable_candidates(self, *, after: tuple[str, str] | None = None,
                                 limit: int = 100, now: float) -> list[tuple[str, str, str]]:
        """每员工最多一项，避免同一员工千条任务挤占候选批次。"""
        if not 1 <= limit <= 100:
            raise ValueError('派发候选最多100项')
        candidates = []
        for owner in sorted(self._states):
            if after is not None and owner <= after:
                continue
            state = self._states[owner]
            due = sorted((entry for entry in state.task_dispatch.values() if
                state.work_tasks[entry['task_id']]['status'] in {'accepted','running','waiting_user'} and
                (state.work_tasks[entry['task_id']].get('cancel_requested',False) or
                 (entry['state'] in {'ready','retry_wait','paused_shutdown'} and entry['due_at'] <= now))),
                key=lambda entry: (not state.work_tasks[entry['task_id']].get('cancel_requested',False),
                                   entry['due_at'],entry['task_id']))
            if due:
                candidates.append((*owner, due[0]['task_id']))
            if len(candidates) == limit:
                break
        return candidates

    async def task_owners(self, after: tuple[str, str] | None = None,
                          limit: int = 100, *, legacy_only: bool = False) -> list[tuple[str, str]]:
        """内部恢复枚举任务所有者，包含已停用员工以完成中断结算。"""
        from server.contexts.workshop.work_tasks.models import needs_recovery

        if not 1 <= limit <= 100:
            raise ValueError('分页数量须为1至100')
        return sorted(owner for owner, state in self._states.items()
            if (after is None or owner > after) and any(needs_recovery(value,state.task_dispatch.get(value['task_id'])) and
                (not legacy_only or value.get('recovery_policy_version',1) == 1)
                for value in state.work_tasks.values()))[:limit]

    async def owners(
        self,
        after: tuple[str, str] | None = None,
        limit: int = 100,
    ) -> list[tuple[str, str]]:
        """内存仅枚举已提交员工，身份由后台提交前 guard 复查。"""
        if not 1 <= limit <= 100:
            raise ValueError("分页数量须为1至100")
        return sorted(owner for owner in self._states if after is None or owner > after)[:limit]

    @asynccontextmanager
    async def transaction(
        self,
        tenant: str,
        user: str,
        guard: Callable[[], Awaitable[None]],
        request_id: str | None = None,
        *, allow_inactive: bool = False,
    ) -> AsyncIterator[WorkspaceState]:
        """复查身份且失败不替换原状态。"""
        from server.kernel.storage.controlplane.models import AuditRecord

        owner = (tenant, user)
        async with AsyncExitStack() as locks:
            if request_id and request_id.startswith('work-task:exec:'):
                await locks.enter_async_context(self._execution_lock)
            await locks.enter_async_context(self._tenant_locks.setdefault(tenant, asyncio.Lock()))
            await locks.enter_async_context(self.employee_lock(tenant, user))
            if not allow_inactive:
                await guard()
            epoch = self._epochs.get(owner, 0)
            original = self._states.get(owner, WorkspaceState())
            state = deepcopy(original)
            state.audits = []
            state.execution_active = [
                {**dispatch, 'tenant_id': owner[0], 'user_id': owner[1],
                 'resources_pending': saved.work_tasks[identifier].get('resources_pending', False)}
                for owner, saved in self._states.items() for identifier, dispatch in saved.task_dispatch.items()
                if dispatch['state'] == 'leased']
            for item in state.items.values():
                ensure_todo_progress(item)
            yield state
            if not allow_inactive:
                await guard()
            if epoch != self._epochs.get(owner, 0):
                raise ConflictError("员工身份已变化，请重新读取工作区")
            from server.contexts.agenda.task_triggers.outbox import derive

            derive(original,state)
            from server.contexts.workshop.work_tasks.activity import derive as derive_activity

            derive_activity(original,state,enabled=self._activity_config.allows(tenant))
            validate_proactive(state)
            validate_notifications(state)
            commit_notifications = None
            if (
                state.pending_notifications
                or state.pending_reminders
                or state.pending_reminder_cancellations
                or state.checks != original.checks
                or state.followups != original.followups
            ):
                if self._notification_sink is None:
                    raise RuntimeError("统一通知存储未绑定")
                commit_notifications = self._notification_sink(tenant, user, state, original)
            audits = [
                AuditRecord(tenant_id=tenant, user_id=user, source="control", **a)
                for a in state.audits
            ]
            commit_usage = self._task_usage(tenant, user, original, state) if self._task_usage else None
            self._audit(audits)
            if commit_usage is not None:
                commit_usage()
            if commit_notifications is not None:
                commit_notifications()
            state.pending_notifications = []
            state.pending_reminders = []
            state.pending_reminder_actors = {}
            state.pending_reminder_cancellations = []
            state.audits = []
            events = list(new_material_events(original, state))
            committed = deepcopy(state)
            if events:
                self._materials.setdefault(owner, {}).update((event.id, event) for event in events)
            self._states[owner] = committed

    async def chat_cleared_after_id(self, tenant: str, user: str) -> int:
        """返回本人主对话清空游标；未清空过为 0。"""
        state = self._states.get((tenant, user))
        if state is None:
            return 0
        return int(state.settings.get("_chat_cleared_after_id", 0))

    async def messages(
        self,
        tenant: str,
        user: str,
        after_id: int,
        limit: int,
        *,
        matter_id: str | None = None,
        before_id: int | None = None,
        latest: bool = False,
        private_only: bool = False,
        source_context_id: str | None = None,
    ) -> list[dict[str, Any]]:
        """返回独立副本，调用者无法修改已保存消息。"""
        state = self._states.get((tenant, user), WorkspaceState())
        found = [
            m
            for m in state.messages
            if m["id"] > after_id
            and (before_id is None or m["id"] < before_id)
            and (matter_id is None or m["matter_id"] == matter_id)
            and (not private_only or not (m.get('source_context_id') or m.get('sources')))
            and (source_context_id is None or m.get('source_context_id') == source_context_id)
        ]
        return deepcopy(found[-limit:] if latest else found[:limit])

    async def stale_routes(self, tenant: str, prefix: str, now: float, *,
                           limit: int = 50) -> list[tuple[str, str, dict[str, Any]]]:
        """扫本租户各员工的幂等字典：认领中、租约大于 0 且已过期的。"""
        found: list[tuple[str, str, dict[str, Any]]] = []
        for (owner_tenant, user), state in sorted(self._states.items()):
            if owner_tenant != tenant:
                continue
            for key, request in sorted(state.requests.items()):
                result = request["result"]
                if (key.startswith(prefix) and result.get("state") == "claimed"
                        and 0 < float(result.get("lease_until", 0)) < now):
                    found.append((user, key, dict(deepcopy(result))))
        return found[:limit]

    async def find_message(self, tenant: str, user: str, request_id: str) -> dict[str, Any] | None:
        """利用幂等字典按请求查已保存消息。"""
        state = self._states.get((tenant, user), WorkspaceState())
        request = state.requests.get(request_id)
        if request is None or "role" not in request["result"]:
            return None
        return dict(deepcopy(request["result"]))

    async def pending_proposals(self, tenant: str, user: str) -> list[dict[str, Any]]:
        """用请求索引排除已确认或取消，聊天不会占分页额度。"""
        state = self._states.get((tenant, user), WorkspaceState())
        found: list[dict[str, Any]] = []
        message_requests = {message["request_id"] for message in state.messages}
        for message in reversed(state.messages):
            request_id = message["request_id"]
            if message["role"] != "assistant" or not request_id.endswith(":assistant"):
                continue
            route = message.get("metadata", {}).get("route", {})
            if not isinstance(route, dict) or not any(
                isinstance(route.get(k), dict) for k in ("workspace_draft", "reminder_draft", "people_draft")
            ):
                continue
            base = request_id[:-10]
            decision = state.requests.get("proposal:" + base)
            if decision is not None and decision["result"].get("state") in (
                "confirmed",
                "cancelled",
            ):
                continue
            if base + ":confirmed" in message_requests or base + ":cancelled" in message_requests:
                continue
            found.append(message)
            if len(found) == 100:
                break
        return deepcopy(found)

    async def proposal_result(
        self, tenant: str, user: str, request_id: str
    ) -> dict[str, Any] | None:
        """没有终态聊天也可通过请求索引恢复已提交回执。"""
        state = self._states.get((tenant, user), WorkspaceState())
        decision = state.requests.get("proposal:" + request_id)
        if decision is None or decision["result"].get("state") not in ("confirmed", "cancelled"):
            return None
        return dict(deepcopy(decision["result"]))
