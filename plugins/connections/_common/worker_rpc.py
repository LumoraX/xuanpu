"""连接器进程外 worker 的公共 stdio JSON-RPC 2.0 工具与序列化辅助（M2）。

严格遵守连接插件边界：不触碰外部进程启动、环境变量或保管库；长期刷新令牌永远不传入 worker，
只由内核按当次 RPC 参数注入短期访问令牌，请求结束立即释放局部引用。
"""

from __future__ import annotations

import asyncio
import json
import sys
from datetime import UTC, datetime
from types import SimpleNamespace
from typing import TYPE_CHECKING, Any, cast
from urllib.parse import urlsplit

import httpx

from plugins.connections._common.errors import SourceUnavailable, UncertainWriteFailed
from plugins.connections._common.grants import Grant, GrantSource
from plugins.connections._common.http import make_client
from server.kernel.connectors.outbound import (
    Invitation,
    InviteResponse,
    OutboundMail,
    OutboundMessage,
    Recipient,
    SendReceipt,
    SendRejected,
)
from server.kernel.connectors.sources import (
    Contact,
    EventDraft,
    EventPatch,
    ExternalEvent,
    ExternalTodo,
    Observation,
    OutwardNotAllowed,
    ReauthRequired,
    SearchUnavailable,
    SourceWriteFailed,
    TodoDraft,
    TodoPatch,
)
from server.kernel.errors import InvalidRequestError, NotFoundError
from server.kernel.scope import EXTERNAL_LABEL, Compartment, Label, Scope

if TYPE_CHECKING:
    from collections.abc import Awaitable, Callable


class _OverrideBaseTransport(httpx.AsyncBaseTransport):
    """仅在显式提供 ``base_url_override`` 时，将请求重写到本地测试端点。"""

    def __init__(self, base_url: str) -> None:
        self._target = urlsplit(base_url)
        self._inner = httpx.AsyncHTTPTransport()

    async def handle_async_request(self, request: httpx.Request) -> httpx.Response:
        """保持原路径与查询串，改写 scheme/host/port 指向本地测试服务。"""
        rewritten = request.url.copy_with(
            scheme=self._target.scheme,
            host=self._target.hostname or "127.0.0.1",
            port=self._target.port,
        )
        proxied = httpx.Request(
            request.method,
            rewritten,
            headers=request.headers,
            content=request.content,
            extensions=request.extensions,
        )
        return await self._inner.handle_async_request(proxied)

    async def aclose(self) -> None:
        """关闭底层传输。"""
        await self._inner.aclose()


def build_worker_http(
    hosts: frozenset[str],
    *,
    timeout: float = 20.0,
    base_url_override: str | None = None,
) -> httpx.AsyncClient:
    """构造带出口白名单的 HTTP 客户端（测试时可显式重定向到本地桩服务）。"""
    inner = _OverrideBaseTransport(base_url_override) if base_url_override else None
    return make_client(hosts, timeout=timeout, transport=inner)


def ephemeral_grant_source(auth: dict[str, Any]) -> GrantSource:
    """用当次 RPC 传入的短期访问令牌构造一次性授权源（不缓存、不持有刷新令牌）。"""
    grant = Grant(
        connection_id=str(auth.get("connection_id") or ""),
        access_token=str(auth.get("access_token") or ""),
        owner_ids=tuple(str(item) for item in (auth.get("owner_ids") or ())),
        account=str(auth.get("account") or ""),
    )

    async def _provide(scope: Scope, *, refresh: bool = False) -> Grant:
        del scope
        if refresh:
            # worker 不持有刷新令牌：访问令牌失效时立即通知内核侧单飞刷新
            raise ReauthRequired(grant.connection_id, "访问令牌已失效，需由内核刷新")
        return grant

    return _provide


def worker_scope(owner_id: str) -> Scope:
    """在独立 worker 子进程内构造用于插件接口签名的局部只读上下文（不触及内核存储）。"""
    return cast("Scope", SimpleNamespace(owner_id=owner_id, compartment=Compartment.private()))


def parse_dt(raw: Any) -> datetime:
    """反序列化 ISO 8601 时间。"""
    return datetime.fromisoformat(str(raw))


def parse_opt_dt(raw: Any) -> datetime | None:
    """反序列化可选 ISO 8601 时间。"""
    return None if raw is None else parse_dt(raw)


def parse_label(raw: Any) -> Label:
    """反序列化 ``Label``，缺省为外部内容标签。"""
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


def dump_label(label: Label) -> dict[str, Any]:
    """序列化 ``Label``。"""
    return {
        "compartment": {"kind": label.compartment.kind, "realm_id": label.compartment.realm_id},
        "trust": label.trust,
        "sensitivity": label.sensitivity,
    }


def dump_observation(obs: Observation) -> dict[str, Any]:
    """序列化 ``Observation``。"""
    return {
        "source": obs.source,
        "external_id": obs.external_id,
        "kind": obs.kind,
        "summary": obs.summary,
        "ref": obs.ref,
        "fetched_at": obs.fetched_at.isoformat(),
        "label": dump_label(obs.label),
    }


def dump_event(ev: ExternalEvent) -> dict[str, Any]:
    """序列化 ``ExternalEvent``。"""
    return {
        "source_id": ev.source_id,
        "external_id": ev.external_id,
        "title": ev.title,
        "start": ev.start.isoformat(),
        "end": ev.end.isoformat(),
        "all_day": ev.all_day,
        "attendees": list(ev.attendees),
        "organizer_is_owner": ev.organizer_is_owner,
        "busy": ev.busy,
        "ref": ev.ref,
        "label": dump_label(ev.label),
        "my_response": ev.my_response,
        "organizer": ev.organizer,
    }


def dump_todo(todo: ExternalTodo) -> dict[str, Any]:
    """序列化 ``ExternalTodo``。"""
    return {
        "source_id": todo.source_id,
        "external_id": todo.external_id,
        "title": todo.title,
        "due": todo.due.isoformat() if todo.due else None,
        "done": todo.done,
        "assigned_to_owner_only": todo.assigned_to_owner_only,
        "ref": todo.ref,
        "label": dump_label(todo.label),
    }


def dump_contact(contact: Contact) -> dict[str, Any]:
    """序列化 ``Contact``。"""
    return {
        "source_id": contact.source_id,
        "external_id": contact.external_id,
        "name": contact.name,
        "emails": list(contact.emails),
        "phones": list(contact.phones),
        "org": contact.org,
        "ref": contact.ref,
        "label": dump_label(contact.label),
    }


def dump_receipt(receipt: SendReceipt) -> dict[str, Any]:
    """序列化 ``SendReceipt``。"""
    return {
        "channel_id": receipt.channel_id,
        "external_id": receipt.external_id,
        "ref": receipt.ref,
        "sent_at": receipt.sent_at.isoformat(),
    }


def load_event_draft(raw: dict[str, Any]) -> EventDraft:
    """反序列化 ``EventDraft``。"""
    return EventDraft(
        title=str(raw["title"]),
        start=parse_dt(raw["start"]),
        end=parse_dt(raw["end"]),
        all_day=bool(raw.get("all_day", False)),
        attendees=tuple(str(x) for x in (raw.get("attendees") or ())),
        organizer_is_owner=bool(raw.get("organizer_is_owner", True)),
        busy=bool(raw.get("busy", True)),
        ref=str(raw.get("ref") or ""),
        label=parse_label(raw["label"]) if raw.get("label") is not None else None,
        client_id=raw.get("client_id"),
        notes=raw.get("notes"),
        timezone=raw.get("timezone"),
    )


def load_event_patch(raw: dict[str, Any]) -> EventPatch:
    """反序列化 ``EventPatch``。"""
    return EventPatch(
        title=raw.get("title"),
        start=parse_opt_dt(raw.get("start")),
        end=parse_opt_dt(raw.get("end")),
        all_day=raw.get("all_day"),
        attendees=tuple(str(x) for x in raw["attendees"]) if raw.get("attendees") is not None else None,
        organizer_is_owner=raw.get("organizer_is_owner"),
        busy=raw.get("busy"),
        ref=raw.get("ref"),
        label=parse_label(raw["label"]) if raw.get("label") is not None else None,
        notes=raw.get("notes"),
        timezone=raw.get("timezone"),
    )


def load_todo_draft(raw: dict[str, Any]) -> TodoDraft:
    """反序列化 ``TodoDraft``。"""
    return TodoDraft(
        title=str(raw["title"]),
        due=parse_opt_dt(raw.get("due")),
        done=bool(raw.get("done", False)),
        assigned_to_owner_only=bool(raw.get("assigned_to_owner_only", True)),
        ref=str(raw.get("ref") or ""),
        label=parse_label(raw["label"]) if raw.get("label") is not None else None,
        client_id=raw.get("client_id"),
        notes=raw.get("notes"),
    )


def load_todo_patch(raw: dict[str, Any]) -> TodoPatch:
    """反序列化 ``TodoPatch``。"""
    return TodoPatch(
        title=raw.get("title"),
        due=parse_opt_dt(raw.get("due")),
        done=raw.get("done"),
        assigned_to_owner_only=raw.get("assigned_to_owner_only"),
        ref=raw.get("ref"),
        label=parse_label(raw["label"]) if raw.get("label") is not None else None,
        notes=raw.get("notes"),
    )


def _load_recipient(raw: dict[str, Any]) -> Recipient:
    """反序列化 ``Recipient``。"""
    return Recipient(
        contact_id=str(raw["contact_id"]),
        name=str(raw["name"]),
        address=str(raw["address"]),
    )


def load_outbound_mail(raw: dict[str, Any]) -> OutboundMail:
    """反序列化 ``OutboundMail``。"""
    return OutboundMail(
        to=tuple(_load_recipient(item) for item in raw["to"]),
        subject=str(raw["subject"]),
        body=str(raw["body"]),
        signature=str(raw["signature"]),
        label=parse_label(raw.get("label")),
        cc=tuple(_load_recipient(item) for item in (raw.get("cc") or ())),
        in_reply_to=raw.get("in_reply_to"),
    )


def load_outbound_message(raw: dict[str, Any]) -> OutboundMessage:
    """反序列化 ``OutboundMessage``。"""
    return OutboundMessage(
        to=_load_recipient(raw["to"]),
        text=str(raw["text"]),
        signature=str(raw["signature"]),
        label=parse_label(raw.get("label")),
    )


def load_invitation(raw: dict[str, Any]) -> Invitation:
    """反序列化 ``Invitation``。"""
    return Invitation(
        title=str(raw["title"]),
        start=parse_dt(raw["start"]),
        end=parse_dt(raw["end"]),
        attendees=tuple(_load_recipient(item) for item in raw["attendees"]),
        signature=str(raw["signature"]),
        label=parse_label(raw.get("label")),
        location=raw.get("location"),
        notes=raw.get("notes"),
    )


def load_invite_response(raw: dict[str, Any]) -> InviteResponse:
    """反序列化 ``InviteResponse``。"""
    return InviteResponse(
        source_id=str(raw["source_id"]),
        event_external_id=str(raw["event_external_id"]),
        response=raw["response"],
        label=parse_label(raw.get("label")),
        note=raw.get("note"),
    )


def encode_error(exc: Exception) -> dict[str, Any]:
    """把连接插件异常编码成结构化 JSON-RPC error 字段。"""
    if isinstance(exc, ReauthRequired):
        return {"code": "reauth_required", "message": str(exc), "data": {"connection_id": exc.connection_id}}
    if isinstance(exc, OutwardNotAllowed):
        return {"code": "outward_not_allowed", "message": str(exc), "data": {}}
    if isinstance(exc, SendRejected):
        return {
            "code": "send_rejected",
            "message": str(exc),
            "data": {"reject_code": exc.reject_code, "retryable": exc.retryable},
        }
    if isinstance(exc, UncertainWriteFailed):
        return {
            "code": "uncertain_write_failed",
            "message": str(exc),
            "data": {"retryable": exc.retryable, "uncertain": True},
        }
    if isinstance(exc, SourceWriteFailed):
        return {
            "code": "source_write_failed",
            "message": str(exc),
            "data": {"retryable": exc.retryable, "uncertain": False},
        }
    if isinstance(exc, SourceUnavailable):
        return {
            "code": "source_unavailable",
            "message": str(exc),
            "data": {"retryable": exc.retryable, "uncertain": exc.uncertain},
        }
    if isinstance(exc, SearchUnavailable):
        return {"code": "search_unavailable", "message": str(exc), "data": {"reason": exc.reason}}
    if isinstance(exc, (InvalidRequestError, ValueError)):
        return {"code": "invalid_request", "message": str(exc), "data": {}}
    if isinstance(exc, NotFoundError):
        return {"code": "not_found", "message": str(exc), "data": {}}
    return {"code": "worker_error", "message": f"{type(exc).__name__}: {exc}", "data": {}}


def utc_now() -> datetime:
    """当前 UTC 时间。"""
    return datetime.now(UTC)


async def serve_stdio(
    handler: Callable[[str, dict[str, Any]], Awaitable[dict[str, Any]]],
) -> None:
    """运行行分隔 JSON-RPC 2.0 over stdio 服务循环。"""
    loop = asyncio.get_running_loop()
    reader = asyncio.StreamReader()
    protocol = asyncio.StreamReaderProtocol(reader)
    await loop.connect_read_pipe(lambda: protocol, sys.stdin)

    while True:
        raw = await reader.readline()
        if not raw:
            break
        req_id: Any = None
        try:
            msg = json.loads(raw.decode("utf-8"))
            req_id = msg.get("id")
            method = str(msg.get("method") or "")
            params = msg.get("params") if isinstance(msg.get("params"), dict) else {}
            result = await handler(method, params)
            reply: dict[str, Any] = {"jsonrpc": "2.0", "id": req_id, "result": result}
        except Exception as exc:
            reply = {"jsonrpc": "2.0", "id": req_id, "error": encode_error(exc)}
        sys.stdout.write(json.dumps(reply, ensure_ascii=False) + "\n")
        sys.stdout.flush()
