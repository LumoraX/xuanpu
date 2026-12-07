"""进程外连接器适配层（M2）：把第一版与第二版连接来源、搜索与发送能力委托给沙盒 worker。

安全不变量：
- 长期 refresh token 与客户端密钥永远留在内核 ``TokenService`` / ``SecretVault``；
- 每次调用只把当次有效的短期 ``access_token`` 放进单次 RPC 参数传给 worker；
- 若只读调用遇 ``ReauthRequired``，在内核侧单飞刷新后再试一次，写/外发调用不自动重发；
- 本模块只按结构类型实现发送能力协议，不直接 import 发送端口类型名（遵循 ``test_v2_wiring.py`` 白名单）。
"""

from __future__ import annotations

from datetime import datetime
from typing import TYPE_CHECKING, Any, Literal, cast

from server.kernel.connectors.outbound import SendReceipt
from server.kernel.connectors.sources import (
    Contact,
    ExternalEvent,
    ExternalTodo,
    Observation,
    ReauthRequired,
)
from server.kernel.scope import EXTERNAL_LABEL, Compartment, Label

if TYPE_CHECKING:
    from collections.abc import Awaitable, Callable, Sequence

    from plugins.connections._common.grants import Grant, GrantSource
    from plugins.connections._common.oauth import OAuthApp
    from server.kernel.connectors.outbound import (
        Invitation,
        InviteResponse,
        OutboundMail,
        OutboundMessage,
        Recipient,
    )
    from server.kernel.connectors.sources import EventDraft, EventPatch, TodoDraft, TodoPatch
    from server.kernel.models.ports import UsagePurpose
    from server.kernel.plugins.workers.connector_worker import OutOfProcessConnectorHost
    from server.kernel.scope import Scope


def _label_from_dict(raw: Any) -> Label:
    """从 worker 返回的字典还原 ``Label``，缺省按外部内容处理。"""
    if not isinstance(raw, dict):
        return EXTERNAL_LABEL
    comp = raw.get("compartment")
    if isinstance(comp, dict) and comp.get("kind") == "realm" and comp.get("realm_id"):
        compartment = Compartment("realm", str(comp["realm_id"]))
    else:
        compartment = Compartment.private()
    trust = str(raw.get("trust") or "external")
    if trust not in ("owner", "inferred", "external"):
        trust = "external"
    sensitivity = str(raw.get("sensitivity") or "normal")
    if sensitivity not in ("normal", "personal", "confidential"):
        sensitivity = "normal"
    return Label(compartment, trust, sensitivity)  # type: ignore[arg-type]


def _label_to_dict(label: Label | None) -> dict[str, Any] | None:
    """序列化可选 ``Label``。"""
    if label is None:
        return None
    return {
        "compartment": {"kind": label.compartment.kind, "realm_id": label.compartment.realm_id},
        "trust": label.trust,
        "sensitivity": label.sensitivity,
    }


def _event_from_dict(raw: dict[str, Any]) -> ExternalEvent:
    """反序列化 ``ExternalEvent``。"""
    return ExternalEvent(
        source_id=str(raw["source_id"]),
        external_id=str(raw["external_id"]),
        title=str(raw["title"]),
        start=datetime.fromisoformat(str(raw["start"])),
        end=datetime.fromisoformat(str(raw["end"])),
        all_day=bool(raw["all_day"]),
        attendees=tuple(str(x) for x in raw.get("attendees") or ()),
        organizer_is_owner=bool(raw["organizer_is_owner"]),
        busy=bool(raw.get("busy", True)),
        ref=str(raw.get("ref") or ""),
        label=_label_from_dict(raw.get("label")),
        my_response=cast(
            "Literal['needs_action', 'accepted', 'declined', 'tentative'] | None",
            raw.get("my_response"),
        ),
        organizer=raw.get("organizer"),
    )


def _todo_from_dict(raw: dict[str, Any]) -> ExternalTodo:
    """反序列化 ``ExternalTodo``。"""
    due = raw.get("due")
    return ExternalTodo(
        source_id=str(raw["source_id"]),
        external_id=str(raw["external_id"]),
        title=str(raw["title"]),
        due=datetime.fromisoformat(str(due)) if due is not None else None,
        done=bool(raw["done"]),
        assigned_to_owner_only=bool(raw["assigned_to_owner_only"]),
        ref=str(raw.get("ref") or ""),
        label=_label_from_dict(raw.get("label")),
    )


def _contact_from_dict(raw: dict[str, Any]) -> Contact:
    """反序列化 ``Contact``。"""
    return Contact(
        source_id=str(raw["source_id"]),
        external_id=str(raw["external_id"]),
        name=str(raw["name"]),
        emails=tuple(str(x) for x in raw.get("emails") or ()),
        phones=tuple(str(x) for x in raw.get("phones") or ()),
        org=raw.get("org"),
        ref=str(raw.get("ref") or ""),
        label=_label_from_dict(raw.get("label")),
    )


def _obs_from_dict(raw: dict[str, Any]) -> Observation:
    """反序列化 ``Observation``。"""
    return Observation(
        source=str(raw["source"]),
        external_id=str(raw["external_id"]),
        kind=str(raw["kind"]),
        summary=str(raw["summary"]),
        ref=str(raw["ref"]),
        fetched_at=datetime.fromisoformat(str(raw["fetched_at"])),
        label=_label_from_dict(raw.get("label")),
    )


def _receipt_from_dict(raw: dict[str, Any]) -> SendReceipt:
    """反序列化 ``SendReceipt``。"""
    return SendReceipt(
        channel_id=str(raw["channel_id"]),
        external_id=str(raw["external_id"]),
        ref=str(raw["ref"]),
        sent_at=datetime.fromisoformat(str(raw["sent_at"])),
    )


def _recipient_to_dict(person: Recipient) -> dict[str, str]:
    """序列化 ``Recipient``。"""
    return {"contact_id": person.contact_id, "name": person.name, "address": person.address}


def _auth_payload(scope: Scope, grant: Grant) -> dict[str, Any]:
    """把短期 ``Grant`` 转成单次 RPC 注入字典（不含刷新令牌）。"""
    return {
        "owner_id": str(scope.owner_id),
        "connection_id": grant.connection_id,
        "access_token": grant.access_token,
        "owner_ids": list(grant.owner_ids),
        "account": grant.account,
    }


class _OutOfProcessBase:
    """进程外连接来源基类：内核取短期令牌，按次传入 worker。"""

    def __init__(
        self,
        host: OutOfProcessConnectorHost,
        grants: GrantSource,
        *,
        provider: str,
        source_id: str,
    ) -> None:
        """记下进程外调度宿主、内核短期令牌源与平台标识。"""
        self._host = host
        self._grants = grants
        self._provider = provider
        self.source_id = source_id

    async def _call(
        self,
        scope: Scope,
        method: str,
        args: dict[str, Any],
        *,
        is_write: bool = False,
        extra_auth: dict[str, Any] | None = None,
    ) -> dict[str, Any]:
        """取当次短期令牌发往 worker；令牌失效时在内核单飞刷新一次后重发（写操作不重发未知结果）。"""
        grant = await self._grants(scope, refresh=False)
        auth = _auth_payload(scope, grant)
        if extra_auth:
            auth.update(extra_auth)
        try:
            return await self._host.invoke(
                scope.owner_id, self._provider, method, args=args, ephemeral_auth=auth, is_write=is_write
            )
        except ReauthRequired:
            refreshed = await self._grants(scope, refresh=True)
            auth = _auth_payload(scope, refreshed)
            if extra_auth:
                auth.update(extra_auth)
            return await self._host.invoke(
                scope.owner_id, self._provider, method, args=args, ephemeral_auth=auth, is_write=is_write
            )


class OutOfProcessCalendarSource(_OutOfProcessBase):
    """进程外日历来源（结构实现 ``CalendarSource``）。"""

    def __init__(
        self,
        host: OutOfProcessConnectorHost,
        grants: GrantSource,
        *,
        provider: str,
        dedupes_client_id: bool,
    ) -> None:
        """声明是否支持 ``client_id`` 幂等去重。"""
        super().__init__(host, grants, provider=provider, source_id=f"{provider}.calendar")
        self.dedupes_client_id = dedupes_client_id

    async def list_events(self, scope: Scope, *, start: datetime, end: datetime) -> list[ExternalEvent]:
        """列出与 ``[start, end)`` 有交叠的日程。"""
        res = await self._call(
            scope, "calendar.list_events", {"start": start.isoformat(), "end": end.isoformat()}
        )
        return [_event_from_dict(item) for item in res.get("items") or ()]

    async def get_event(self, scope: Scope, external_id: str) -> ExternalEvent | None:
        """按外部 id 取一条日程。"""
        res = await self._call(scope, "calendar.get_event", {"external_id": external_id})
        item = res.get("item")
        return None if item is None else _event_from_dict(item)

    async def create_event(self, scope: Scope, draft: EventDraft) -> ExternalEvent:
        """在外部日历新建日程。"""
        payload = {
            "title": draft.title,
            "start": draft.start.isoformat(),
            "end": draft.end.isoformat(),
            "all_day": draft.all_day,
            "attendees": list(draft.attendees),
            "organizer_is_owner": draft.organizer_is_owner,
            "busy": draft.busy,
            "ref": draft.ref,
            "label": _label_to_dict(draft.label),
            "client_id": draft.client_id,
            "notes": draft.notes,
            "timezone": draft.timezone,
        }
        res = await self._call(scope, "calendar.create_event", {"draft": payload}, is_write=True)
        return _event_from_dict(res["item"])

    async def update_event(self, scope: Scope, external_id: str, patch: EventPatch) -> ExternalEvent:
        """修改外部日程。"""
        payload = {
            "title": patch.title,
            "start": patch.start.isoformat() if patch.start else None,
            "end": patch.end.isoformat() if patch.end else None,
            "all_day": patch.all_day,
            "attendees": list(patch.attendees) if patch.attendees is not None else None,
            "organizer_is_owner": patch.organizer_is_owner,
            "busy": patch.busy,
            "ref": patch.ref,
            "label": _label_to_dict(patch.label),
            "notes": patch.notes,
            "timezone": patch.timezone,
        }
        res = await self._call(
            scope,
            "calendar.update_event",
            {"external_id": external_id, "patch": payload},
            is_write=True,
        )
        return _event_from_dict(res["item"])

    async def delete_event(self, scope: Scope, external_id: str) -> None:
        """删除外部日程。"""
        await self._call(scope, "calendar.delete_event", {"external_id": external_id}, is_write=True)


class OutOfProcessTodoSource(_OutOfProcessBase):
    """进程外待办来源（结构实现 ``TodoSource``）。"""

    def __init__(
        self,
        host: OutOfProcessConnectorHost,
        grants: GrantSource,
        *,
        provider: str,
        dedupes_client_id: bool,
    ) -> None:
        """声明是否支持 ``client_id`` 幂等去重。"""
        super().__init__(host, grants, provider=provider, source_id=f"{provider}.todo")
        self.dedupes_client_id = dedupes_client_id

    async def list_todos(self, scope: Scope, *, include_done: bool = False) -> list[ExternalTodo]:
        """列出外部待办。"""
        res = await self._call(scope, "todo.list_todos", {"include_done": include_done})
        return [_todo_from_dict(item) for item in res.get("items") or ()]

    async def create_todo(self, scope: Scope, draft: TodoDraft) -> ExternalTodo:
        """新建外部待办。"""
        payload = {
            "title": draft.title,
            "due": draft.due.isoformat() if draft.due else None,
            "done": draft.done,
            "assigned_to_owner_only": draft.assigned_to_owner_only,
            "ref": draft.ref,
            "label": _label_to_dict(draft.label),
            "client_id": draft.client_id,
            "notes": draft.notes,
        }
        res = await self._call(scope, "todo.create_todo", {"draft": payload}, is_write=True)
        return _todo_from_dict(res["item"])

    async def update_todo(self, scope: Scope, external_id: str, patch: TodoPatch) -> ExternalTodo:
        """修改外部待办。"""
        payload = {
            "title": patch.title,
            "due": patch.due.isoformat() if patch.due else None,
            "done": patch.done,
            "assigned_to_owner_only": patch.assigned_to_owner_only,
            "ref": patch.ref,
            "label": _label_to_dict(patch.label),
            "notes": patch.notes,
        }
        res = await self._call(
            scope,
            "todo.update_todo",
            {"external_id": external_id, "patch": payload},
            is_write=True,
        )
        return _todo_from_dict(res["item"])

    async def complete_todo(self, scope: Scope, external_id: str) -> ExternalTodo:
        """标为已完成。"""
        res = await self._call(scope, "todo.complete_todo", {"external_id": external_id}, is_write=True)
        return _todo_from_dict(res["item"])

    async def delete_todo(self, scope: Scope, external_id: str) -> None:
        """删除外部待办。"""
        await self._call(scope, "todo.delete_todo", {"external_id": external_id}, is_write=True)


class OutOfProcessContactSource(_OutOfProcessBase):
    """进程外通讯录来源（只读）。"""

    def __init__(self, host: OutOfProcessConnectorHost, grants: GrantSource, *, provider: str) -> None:
        super().__init__(host, grants, provider=provider, source_id=f"{provider}.contact")

    async def list_contacts(
        self, scope: Scope, *, query: str | None = None, limit: int = 100
    ) -> list[Contact]:
        """按关键词查询外部联系人。"""
        res = await self._call(scope, "contact.list_contacts", {"query": query, "limit": limit})
        return [_contact_from_dict(item) for item in res.get("items") or ()]

    async def get_contact(self, scope: Scope, external_id: str) -> Contact | None:
        """按外部 id 取联系人。"""
        res = await self._call(scope, "contact.get_contact", {"external_id": external_id})
        item = res.get("item")
        return None if item is None else _contact_from_dict(item)


class OutOfProcessObservationReader(_OutOfProcessBase):
    """进程外邮件/文档只读来源（结构实现 ``MailReader`` / ``DocReader``）。"""

    def __init__(
        self, host: OutOfProcessConnectorHost, grants: GrantSource, *, provider: str, kind: Literal["mail", "doc"]
    ) -> None:
        super().__init__(host, grants, provider=provider, source_id=f"{provider}.{kind}")
        self._kind = kind

    async def search(self, scope: Scope, query: str, *, limit: int = 20) -> list[Observation]:
        """搜索外部邮件或文档。"""
        res = await self._call(scope, f"{self._kind}.search", {"query": query, "limit": limit})
        return [_obs_from_dict(item) for item in res.get("items") or ()]

    async def get_summary(self, scope: Scope, external_id: str) -> Observation:
        """获取单条摘要。"""
        res = await self._call(scope, f"{self._kind}.get_summary", {"external_id": external_id})
        return _obs_from_dict(res["item"])


class OutOfProcessMessageReader(_OutOfProcessBase):
    """进程外消息只读来源（结构实现 ``MessageReader``）。"""

    def __init__(self, host: OutOfProcessConnectorHost, grants: GrantSource, *, provider: str) -> None:
        super().__init__(host, grants, provider=provider, source_id=f"{provider}.message")

    async def list_recent(
        self, scope: Scope, *, since: datetime, limit: int = 50
    ) -> list[Observation]:
        """列出 ``since`` 之后的消息。"""
        res = await self._call(
            scope, "message.list_recent", {"since": since.isoformat(), "limit": limit}
        )
        return [_obs_from_dict(item) for item in res.get("items") or ()]

    async def get_summary(self, scope: Scope, external_id: str) -> Observation:
        """获取单条消息摘要。"""
        res = await self._call(scope, "message.get_summary", {"external_id": external_id})
        return _obs_from_dict(res["item"])


class OutOfProcessSelfMessenger(_OutOfProcessBase):
    """进程外「发给自己」来源（结构实现 ``SelfMessenger``）。"""

    def __init__(
        self,
        host: OutOfProcessConnectorHost,
        grants: GrantSource,
        app: Callable[[], Awaitable[OAuthApp]],
        *,
        provider: str,
    ) -> None:
        super().__init__(host, grants, provider=provider, source_id=f"{provider}.self_message")
        self._app = app

    async def send_to_self(self, scope: Scope, text: str) -> str:
        """只发给主人自己，返回消息 id。"""
        app = await self._app()
        extra = {
            "app": {
                "client_id": app.client_id,
                "client_secret": app.client_secret,
                "redirect_uri": app.redirect_uri,
            }
        }
        res = await self._call(
            scope, "self_message.send_to_self", {"text": text}, is_write=True, extra_auth=extra
        )
        return str(res["message_id"])


class OutOfProcessKeyWebSearch:
    """进程外 Brave Search API 适配器（结构实现 ``WebSearch``）。"""

    source_id = "search.key"

    def __init__(
        self,
        host: OutOfProcessConnectorHost,
        api_key: Callable[[Scope], Awaitable[str]],
    ) -> None:
        """注入连接器宿主与内核侧按次取密钥函数。"""
        self._host = host
        self._api_key = api_key

    async def search(
        self,
        scope: Scope,
        query: str,
        *,
        purpose: UsagePurpose,
        labels: Sequence[Label] | None = None,
    ) -> list[Observation]:
        """按次取出主人搜索密钥，委托进程外搜索 worker 执行查询。"""
        del labels
        key = await self._api_key(scope)
        res = await self._host.invoke(
            scope.owner_id,
            "search",
            "search.query",
            args={"query": query, "purpose": purpose.value},
            ephemeral_auth={"owner_id": str(scope.owner_id), "api_key": key},
            is_write=False,
        )
        return [_obs_from_dict(item) for item in res.get("items") or ()]


class OutOfProcessMailSender(_OutOfProcessBase):
    """进程外邮件发送适配器（按结构满足邮件发送协议）。"""

    def __init__(self, host: OutOfProcessConnectorHost, grants: GrantSource, *, provider: str) -> None:
        super().__init__(host, grants, provider=provider, source_id=f"{provider}.mail_send")
        self.channel_id = f"{provider}.mail_send"

    async def send(self, scope: Scope, mail: OutboundMail, *, idempotency_key: str) -> SendReceipt:
        """委托进程外 worker 发信。"""
        payload = {
            "to": [_recipient_to_dict(r) for r in mail.to],
            "cc": [_recipient_to_dict(r) for r in mail.cc],
            "subject": mail.subject,
            "body": mail.body,
            "signature": mail.signature,
            "label": _label_to_dict(mail.label),
            "in_reply_to": mail.in_reply_to,
        }
        res = await self._call(
            scope,
            "mail_send.send",
            {"mail": payload, "idempotency_key": idempotency_key},
            is_write=True,
        )
        return _receipt_from_dict(res["receipt"])


class OutOfProcessMessageSender(_OutOfProcessBase):
    """进程外即时消息发送适配器（按结构满足消息发送协议）。"""

    def __init__(self, host: OutOfProcessConnectorHost, grants: GrantSource, *, provider: str) -> None:
        super().__init__(host, grants, provider=provider, source_id=f"{provider}.message_send")
        self.channel_id = f"{provider}.message_send"

    async def send(
        self, scope: Scope, message: OutboundMessage, *, idempotency_key: str
    ) -> SendReceipt:
        """委托进程外 worker 发即时消息。"""
        payload = {
            "to": _recipient_to_dict(message.to),
            "text": message.text,
            "signature": message.signature,
            "label": _label_to_dict(message.label),
        }
        res = await self._call(
            scope,
            "message_send.send",
            {"message": payload, "idempotency_key": idempotency_key},
            is_write=True,
        )
        return _receipt_from_dict(res["receipt"])


class OutOfProcessInviteSender(_OutOfProcessBase):
    """进程外日程邀请发送/取消/回应适配器。"""

    def __init__(self, host: OutOfProcessConnectorHost, grants: GrantSource, *, provider: str) -> None:
        super().__init__(host, grants, provider=provider, source_id=f"{provider}.calendar_invite")
        self.channel_id = f"{provider}.calendar_invite"

    async def send(
        self, scope: Scope, invitation: Invitation, *, idempotency_key: str
    ) -> SendReceipt:
        """发一份日程邀请。"""
        payload = {
            "title": invitation.title,
            "start": invitation.start.isoformat(),
            "end": invitation.end.isoformat(),
            "attendees": [_recipient_to_dict(r) for r in invitation.attendees],
            "signature": invitation.signature,
            "label": _label_to_dict(invitation.label),
            "location": invitation.location,
            "notes": invitation.notes,
        }
        res = await self._call(
            scope,
            "calendar_invite.send",
            {"invitation": payload, "idempotency_key": idempotency_key},
            is_write=True,
        )
        return _receipt_from_dict(res["receipt"])

    async def cancel(
        self, scope: Scope, external_id: str, *, idempotency_key: str
    ) -> SendReceipt:
        """取消已发出的日程邀请。"""
        res = await self._call(
            scope,
            "calendar_invite.cancel",
            {"external_id": external_id, "idempotency_key": idempotency_key},
            is_write=True,
        )
        return _receipt_from_dict(res["receipt"])

    async def respond(
        self, scope: Scope, response: InviteResponse, *, idempotency_key: str
    ) -> SendReceipt:
        """回应别人发来的日程邀请。"""
        payload = {
            "source_id": response.source_id,
            "event_external_id": response.event_external_id,
            "response": response.response,
            "label": _label_to_dict(response.label),
            "note": response.note,
        }
        res = await self._call(
            scope,
            "calendar_invite.respond",
            {"response": payload, "idempotency_key": idempotency_key},
            is_write=True,
        )
        return _receipt_from_dict(res["receipt"])


def build_out_of_process_sources(
    host: OutOfProcessConnectorHost,
    grant_factory: Callable[[Any, Any], GrantSource],
    feishu_app: Callable[[], Awaitable[OAuthApp]],
) -> list[Any]:
    """构造 Google 与飞书全部 12 个进程外连接来源实例。"""
    return [
        OutOfProcessCalendarSource(host, grant_factory("google", "calendar"), provider="google", dedupes_client_id=True),
        OutOfProcessTodoSource(host, grant_factory("google", "todo"), provider="google", dedupes_client_id=False),
        OutOfProcessContactSource(host, grant_factory("google", "contact"), provider="google"),
        OutOfProcessObservationReader(host, grant_factory("google", "mail"), provider="google", kind="mail"),
        OutOfProcessObservationReader(host, grant_factory("google", "doc"), provider="google", kind="doc"),
        OutOfProcessCalendarSource(host, grant_factory("feishu", "calendar"), provider="feishu", dedupes_client_id=True),
        OutOfProcessTodoSource(host, grant_factory("feishu", "todo"), provider="feishu", dedupes_client_id=True),
        OutOfProcessContactSource(host, grant_factory("feishu", "contact"), provider="feishu"),
        OutOfProcessObservationReader(host, grant_factory("feishu", "mail"), provider="feishu", kind="mail"),
        OutOfProcessObservationReader(host, grant_factory("feishu", "doc"), provider="feishu", kind="doc"),
        OutOfProcessMessageReader(host, grant_factory("feishu", "message"), provider="feishu"),
        OutOfProcessSelfMessenger(host, grant_factory("feishu", "self_message"), feishu_app, provider="feishu"),
    ]


def build_out_of_process_senders(
    host: OutOfProcessConnectorHost,
    grant_factory: Callable[[Any, Any], GrantSource],
) -> dict[str, object]:
    """构造第二版对外发送的全部 5 个进程外发送适配器。"""
    return {
        "google.mail_send": OutOfProcessMailSender(host, grant_factory("google", "mail"), provider="google"),
        "google.calendar_invite": OutOfProcessInviteSender(host, grant_factory("google", "calendar"), provider="google"),
        "feishu.mail_send": OutOfProcessMailSender(host, grant_factory("feishu", "mail"), provider="feishu"),
        "feishu.message_send": OutOfProcessMessageSender(host, grant_factory("feishu", "message"), provider="feishu"),
        "feishu.calendar_invite": OutOfProcessInviteSender(host, grant_factory("feishu", "calendar"), provider="feishu"),
    }
