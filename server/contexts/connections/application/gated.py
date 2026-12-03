"""过闸包装：每次出网都是 判定、调插件、留痕；各 ``Gated*`` 与来源端口的签名完全一致。

流程（``GateCall.run``）：先过连接守卫（没连、没打开、要重新授权都不进闸门），再向闸门要判定，
放行才调插件，结果不管成败都留痕。结果不明（超时、写遇 5xx、被取消）记 ``unknown``，
**从不自动重发**；写操作带幂等键，让闸门的 R0 挡住不明之后的同一次重发。

给闸门的摘要只写「读你的 Google 日历（12 月 1 日到 12 月 7 日）」这一级：
标题、正文、查询词、外部 id 一律不进摘要。
"""

from __future__ import annotations

import dataclasses
import hashlib
import json
import logging
from datetime import timedelta
from enum import Enum
from typing import TYPE_CHECKING, Any, Literal, cast

import anyio

from plugins.connections._common.errors import is_uncertain
from server.kernel.connectors.sources import ReauthRequired
from server.kernel.errors import PermissionDeniedError
from server.kernel.gate.ports import EffectClass, GateRequest, Origin
from server.kernel.scope import EXTERNAL_LABEL, OWNER_LABEL, Label

if TYPE_CHECKING:
    from collections.abc import Awaitable, Callable, Mapping
    from datetime import datetime

    from server.contexts.connections.application import Provider
    from server.contexts.connections.application.guard import ConnectionGuard
    from server.contexts.connections.domain.models import Connection
    from server.kernel.connectors.sources import (
        CalendarSource,
        Contact,
        ContactSource,
        DocReader,
        EventDraft,
        EventPatch,
        ExternalEvent,
        ExternalTodo,
        MailReader,
        MessageReader,
        Observation,
        SelfMessenger,
        SourceKind,
        TodoDraft,
        TodoPatch,
        TodoSource,
    )
    from server.kernel.gate.ports import Change, Gate
    from server.kernel.models.ports import UsagePurpose
    from server.kernel.scope import Scope

logger = logging.getLogger(__name__)

PROVIDER_NAMES: Mapping[str, str] = {"google": "Google", "feishu": "飞书"}
"""摘要里用的平台名。"""

KIND_NAMES: Mapping[str, str] = {
    "calendar": "日历", "todo": "待办", "contact": "通讯录", "mail": "邮件",
    "doc": "文档", "message": "消息", "self_message": "自己的消息",
}
"""摘要里用的来源种类名。"""

CLEANUP_SECONDS = 5.0
"""调用失败或被取消后，屏蔽取消做收尾（标重新授权、留痕）的时限（秒）。"""


class GateDenied(PermissionDeniedError):
    """闸门没放行：带理由与判定号，插件一次都没调。"""

    code = "gate_denied"

    def __init__(self, reason: str, decision_id: str) -> None:
        """记下理由与判定号。"""
        super().__init__(reason)
        self.reason = reason
        self.decision_id = decision_id


def _encode(value: Any) -> Any:
    """规范 JSON 里放不下的值：时间、枚举、dataclass。"""
    if dataclasses.is_dataclass(value) and not isinstance(value, type):
        return dataclasses.asdict(value)
    if isinstance(value, Enum):
        return value.value
    if hasattr(value, "isoformat"):
        return value.isoformat()
    raise TypeError(f"算幂等键时遇到不认识的类型：{type(value).__name__}")


def idempotency_key(action: str, payload: Mapping[str, Any]) -> str:
    """幂等键：动作名加规范 JSON（键排序、紧凑）入参的 sha256。"""
    raw = json.dumps(payload, sort_keys=True, separators=(",", ":"), ensure_ascii=False,
                     default=_encode)
    return f"{action}:{hashlib.sha256(raw.encode()).hexdigest()}"


def origin_and_labels(scope: Scope, effect: EffectClass,
                      labels: tuple[Label, ...] | None) -> tuple[Origin, tuple[Label, ...]]:
    """按取舍 6 定来源与标签。

    主人本人（``actor.kind == "owner"`` 且 ``actor.id == owner_id``，同命令总线）：
    ``OWNER_SAID``、标签缺省主人标签。其余执行者：``BUTLER_DRAFTED``，
    标签缺省按外部内容算（宁可多拒）；标签里有外部内容一律 ``EXTERNAL_DERIVED``。
    例外是联网搜索：非主人又没带标签时，查询词从哪来不明，不冒称主人标签，
    输入标签留空、来源记 ``BUTLER_DRAFTED``；带了外部标签则按上面的规则（R2 会拒）。
    """
    actor = scope.actor
    owner = actor.kind == "owner" and actor.id == scope.owner_id
    if labels is None:
        if owner:
            labels = (OWNER_LABEL,)
        elif effect == EffectClass.SEARCH:
            labels = ()
        else:
            labels = (EXTERNAL_LABEL,)
    if any(label.trust == "external" for label in labels):
        return Origin.EXTERNAL_DERIVED, labels
    return (Origin.OWNER_SAID if owner else Origin.BUTLER_DRAFTED), labels


class GateCall:
    """过闸调用器：守卫、判定、调插件、留痕。"""

    def __init__(self, *, gate: Provider[Gate], guard: ConnectionGuard) -> None:
        """注入闸门（延迟取）与连接守卫。"""
        self._gate = gate
        self._guard = guard

    async def run[T](
        self, scope: Scope, *, provider: str, kind: str, op: str, effect: EffectClass,
        summary: str, change: Change, labels: tuple[Label, ...] | None,
        key_payload: Mapping[str, Any] | None, call: Callable[[], Awaitable[T]],
        purpose: UsagePurpose | None = None,
        receipt: Callable[[T], str | None] = lambda _: None,
    ) -> T:
        """过一次闸：守卫、判定、调插件、留痕。

        搜索（``provider == "search"``）不看连接守卫、目标为空；其余目标是 ``"self"``。
        没放行抛 ``GateDenied``；插件抛 ``ReauthRequired`` 先标连接再记 failed 后原样抛；
        其它异常带 ``uncertain`` 记 unknown 否则 failed；被取消屏蔽取消记 unknown。
        读与搜索（``change == "none"``）没有效应可言，结果不明或被取消也记 failed，
        免得把没发生什么的事推进主人的「等我」队列。

        ``kind`` 是 ``str`` 而不是 ``SourceKind``：搜索传的是 ``"model"`` / ``"key"``，
        不是来源种类（此时不过连接守卫）。
        """
        searching = provider == "search"
        conn = None if searching else await self._guard.check(
            scope, provider, cast("SourceKind", kind))
        action = f"connections.{provider}.{kind}.{op}"
        origin, input_labels = origin_and_labels(scope, effect, labels)
        gate = self._gate()
        decision = await gate.decide(GateRequest(
            scope=scope, effect=effect, action=action, target=None if searching else "self",
            input_labels=input_labels, origin=origin, summary=summary, change=change,
            purpose=purpose,
            idempotency_key=None if key_payload is None else idempotency_key(action, key_payload)))
        if decision.verdict != "allow":
            raise GateDenied(decision.reason, decision.decision_id)
        try:
            result = await call()
        except BaseException as exc:
            await self._settle_failure(scope, decision.decision_id, exc, change)
            raise
        await self._settle_success(scope, decision.decision_id, receipt(result), conn)
        return result

    async def _settle_success(self, scope: Scope, decision_id: str, receipt_ref: str | None,
                              conn: Connection | None) -> None:
        """成功后的收尾：屏蔽取消、限时记 done，再顺手记「最近一次成功」。

        不管此时有没有被取消，一次判定都要有一个结果。``record`` 出错照常上抛；
        「最近一次成功」只是提示，出错记日志，不让已经办成的事变成失败。
        """
        with anyio.move_on_after(CLEANUP_SECONDS, shield=True) as cleanup:
            await self._gate().record(scope, decision_id, outcome="done",
                                      receipt_ref=receipt_ref)
            if conn is not None:
                try:
                    await self._guard.succeeded(scope, conn)
                except Exception:
                    logger.exception("记连接 %s 的最近一次成功失败", conn.id)
        if cleanup.cancelled_caught:
            logger.warning("给判定 %s 记 done 超时", decision_id)

    async def _settle_failure(self, scope: Scope, decision_id: str, exc: BaseException,
                              change: Change) -> None:
        """调用失败或被取消后的收尾：授权失效先标连接，再按结果记 failed 或 unknown。

        屏蔽取消、限时做完；收尾自己出错只记日志，抛出去的仍是调用本身的原始错误。
        """
        outcome: Literal["failed", "unknown"] = "failed"
        uncertain = isinstance(exc, anyio.get_cancelled_exc_class()) or is_uncertain(exc)
        if change != "none" and not isinstance(exc, ReauthRequired) and uncertain:
            outcome = "unknown"
        with anyio.move_on_after(CLEANUP_SECONDS, shield=True) as cleanup:
            if isinstance(exc, ReauthRequired):
                try:
                    await self._guard.reauth(scope, exc.connection_id)
                except Exception:
                    logger.exception("把连接 %s 标成要重新授权失败", exc.connection_id)
            try:
                await self._gate().record(scope, decision_id, outcome=outcome, receipt_ref=None)
            except Exception:
                logger.exception("给判定 %s 记结果 %s 失败", decision_id, outcome)
        if cleanup.cancelled_caught:
            logger.warning("给判定 %s 记结果超时", decision_id)


def _day(at: datetime) -> str:
    """「12 月 1 日」。"""
    return f"{at.month} 月 {at.day} 日"


def _span(start: datetime, end: datetime) -> str:
    """区间 [start, end) 的日期范围；末日取区间内最后一刻所在的日子。"""
    last = end - timedelta(microseconds=1) if end > start else end
    return f"{_day(start)}到 {_day(last)}"


class _Gated:
    """各包装共用：包装谁、哪一家、过闸调用器，以及摘要的拼法。"""

    kind: SourceKind

    def __init__(self, inner: Any, *, provider: str, call: GateCall) -> None:
        """记下被包装的来源、平台名与过闸调用器。"""
        self._inner = inner
        self._provider = provider
        self._call = call
        self.source_id: str = inner.source_id

    def _what(self) -> str:
        """「你的 Google 日历」。"""
        return f"你的 {PROVIDER_NAMES.get(self._provider, self._provider)} {KIND_NAMES[self.kind]}"

    async def _read[T](self, scope: Scope, op: str, detail: str, call: Callable[[], Awaitable[T]],
                       ) -> T:
        """过闸读一次：``READ_EXTERNAL``、不改东西、没有幂等键。"""
        return await self._call.run(
            scope, provider=self._provider, kind=self.kind, op=op,
            effect=EffectClass.READ_EXTERNAL, summary=f"读{self._what()}{detail}", change="none",
            labels=None, key_payload=None, call=call)

    async def _write[T](self, scope: Scope, op: str, verb: str, change: Change,
                        payload: Mapping[str, Any], label: Label | None,
                        call: Callable[[], Awaitable[T]],
                        receipt: Callable[[T], str | None] = lambda _: None,
                        *, keyed: bool = True) -> T:
        """过闸写一次：改主人自己地盘（``OWNER_DOMAIN``），默认带幂等键。

        ``keyed=False`` 用于带 ``client_id`` 且来源自己去重的新建：重发由对方去重、安全，
        不给闸门键，免得 R0 挡住正是要的那次重试。
        """
        return await self._call.run(
            scope, provider=self._provider, kind=self.kind, op=op,
            effect=EffectClass.OWNER_DOMAIN, summary=f"{verb}{self._what()}里的一项",
            change=change, labels=None if label is None else (label,),
            key_payload=payload if keyed else None, call=call, receipt=receipt)

    def _keyed(self, client_id: str | None) -> bool:
        """这次新建要不要给闸门幂等键：带 ``client_id`` 且来源去重的不给。"""
        return client_id is None or not self._inner.dedupes_client_id


class GatedCalendar(_Gated):
    """过闸的日历。"""

    kind: SourceKind = "calendar"

    @property
    def dedupes_client_id(self) -> bool:
        """被包装的来源是否按 ``client_id`` 去重（协议要求声明；事务据此定重试前要不要按内容核对）。"""
        return bool(self._inner.dedupes_client_id)

    async def list_events(self, scope: Scope, *, start: datetime,
                          end: datetime) -> list[ExternalEvent]:
        """与 [start, end) 有交叠的日程。"""
        inner: CalendarSource = self._inner
        return await self._read(scope, "list_events", f"（{_span(start, end)}）",
                                lambda: inner.list_events(scope, start=start, end=end))

    async def get_event(self, scope: Scope, external_id: str) -> ExternalEvent | None:
        """取一条日程；摘要不含外部 id。"""
        inner: CalendarSource = self._inner
        return await self._read(scope, "get_event", "里的一项",
                                lambda: inner.get_event(scope, external_id))

    async def create_event(self, scope: Scope, draft: EventDraft) -> ExternalEvent:
        """新建日程；带 ``client_id`` 且来源去重时不给闸门幂等键。"""
        inner: CalendarSource = self._inner
        return await self._write(scope, "create_event", "在", "create", {"draft": draft},
                                 draft.label, lambda: inner.create_event(scope, draft),
                                 lambda ev: ev.external_id, keyed=self._keyed(draft.client_id))

    async def update_event(self, scope: Scope, external_id: str,
                           patch: EventPatch) -> ExternalEvent:
        """改日程。"""
        inner: CalendarSource = self._inner
        return await self._write(
            scope, "update_event", "修改", "modify",
            {"external_id": external_id, "patch": patch}, patch.label,
            lambda: inner.update_event(scope, external_id, patch), lambda ev: ev.external_id)

    async def delete_event(self, scope: Scope, external_id: str) -> None:
        """删日程。"""
        inner: CalendarSource = self._inner
        return await self._write(scope, "delete_event", "删除", "delete",
                                 {"external_id": external_id}, None,
                                 lambda: inner.delete_event(scope, external_id))


class GatedTodos(_Gated):
    """过闸的待办。"""

    kind: SourceKind = "todo"

    @property
    def dedupes_client_id(self) -> bool:
        """被包装的来源是否按 ``client_id`` 去重（协议要求声明；事务据此定重试前要不要按内容核对）。"""
        return bool(self._inner.dedupes_client_id)

    async def list_todos(self, scope: Scope, *, include_done: bool = False) -> list[ExternalTodo]:
        """列出待办。"""
        inner: TodoSource = self._inner
        return await self._read(scope, "list_todos", "（含已完成）" if include_done else "",
                                lambda: inner.list_todos(scope, include_done=include_done))

    async def create_todo(self, scope: Scope, draft: TodoDraft) -> ExternalTodo:
        """新建待办；带 ``client_id`` 且来源去重时不给闸门幂等键（Google Tasks 不去重，照给）。"""
        inner: TodoSource = self._inner
        return await self._write(scope, "create_todo", "在", "create", {"draft": draft},
                                 draft.label, lambda: inner.create_todo(scope, draft),
                                 lambda t: t.external_id, keyed=self._keyed(draft.client_id))

    async def update_todo(self, scope: Scope, external_id: str, patch: TodoPatch) -> ExternalTodo:
        """改待办。"""
        inner: TodoSource = self._inner
        return await self._write(
            scope, "update_todo", "修改", "modify", {"external_id": external_id, "patch": patch},
            patch.label, lambda: inner.update_todo(scope, external_id, patch),
            lambda t: t.external_id)

    async def complete_todo(self, scope: Scope, external_id: str) -> ExternalTodo:
        """标为完成。"""
        inner: TodoSource = self._inner
        return await self._write(scope, "complete_todo", "完成", "modify",
                                 {"external_id": external_id}, None,
                                 lambda: inner.complete_todo(scope, external_id),
                                 lambda t: t.external_id)

    async def delete_todo(self, scope: Scope, external_id: str) -> None:
        """删待办。"""
        inner: TodoSource = self._inner
        return await self._write(scope, "delete_todo", "删除", "delete",
                                 {"external_id": external_id}, None,
                                 lambda: inner.delete_todo(scope, external_id))


class GatedContacts(_Gated):
    """过闸的通讯录（只读）。"""

    kind: SourceKind = "contact"

    async def list_contacts(self, scope: Scope, *, query: str | None = None,
                            limit: int = 100) -> list[Contact]:
        """按名字、邮箱查。"""
        inner: ContactSource = self._inner
        return await self._read(scope, "list_contacts", "" if query is None else "（按关键词查）",
                                lambda: inner.list_contacts(scope, query=query, limit=limit))

    async def get_contact(self, scope: Scope, external_id: str) -> Contact | None:
        """按 id 取。"""
        inner: ContactSource = self._inner
        return await self._read(scope, "get_contact", "里的一个人",
                                lambda: inner.get_contact(scope, external_id))


class _GatedObservations(_Gated):
    """邮件、文档、消息三类只读来源共用的 ``get_summary``。"""

    async def get_summary(self, scope: Scope, external_id: str) -> Observation:
        """一项的摘要。"""
        inner: MailReader | DocReader | MessageReader = self._inner
        return await self._read(scope, "get_summary", "里的一项",
                                lambda: inner.get_summary(scope, external_id))


class GatedMail(_GatedObservations):
    """过闸的邮件（只读）。"""

    kind: SourceKind = "mail"

    async def search(self, scope: Scope, query: str, *, limit: int = 20) -> list[Observation]:
        """搜邮件；摘要只写查询词字数。"""
        inner: MailReader = self._inner
        return await self._read(scope, "search", f"（查询 {len(query)} 字）",
                                lambda: inner.search(scope, query, limit=limit))


class GatedDocs(_GatedObservations):
    """过闸的文档（只读）。"""

    kind: SourceKind = "doc"

    async def search(self, scope: Scope, query: str, *, limit: int = 20) -> list[Observation]:
        """搜文档；摘要只写查询词字数。"""
        inner: DocReader = self._inner
        return await self._read(scope, "search", f"（查询 {len(query)} 字）",
                                lambda: inner.search(scope, query, limit=limit))


class GatedMessages(_GatedObservations):
    """过闸的消息（只读）。"""

    kind: SourceKind = "message"

    async def list_recent(self, scope: Scope, *, since: datetime,
                          limit: int = 50) -> list[Observation]:
        """``since`` 之后的消息。"""
        inner: MessageReader = self._inner
        return await self._read(scope, "list_recent", f"（自 {_day(since)}起）",
                                lambda: inner.list_recent(scope, since=since, limit=limit))


class GatedSelfMessenger(_Gated):
    """过闸的「发给自己」：对外发声但目标只能是主人自己。"""

    kind: SourceKind = "self_message"

    async def send_to_self(self, scope: Scope, text: str) -> str:
        """只发给主人自己；摘要不含正文，返回消息 id。"""
        inner: SelfMessenger = self._inner
        return await self._call.run(
            scope, provider=self._provider, kind=self.kind, op="send_to_self",
            effect=EffectClass.OUTWARD,
            summary=f"给你自己发一条{PROVIDER_NAMES.get(self._provider, self._provider)}消息",
            change="create", labels=None, key_payload={"text": text},
            call=lambda: inner.send_to_self(scope, text), receipt=lambda message_id: message_id)
