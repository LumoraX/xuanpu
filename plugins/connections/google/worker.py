"""Google 进程外连接器 worker（M2；stdio JSON-RPC 2.0）。

长期刷新令牌不进入本进程，每次调用由内核按次传入短期访问令牌，调用结束即释放。
"""

from __future__ import annotations

import asyncio
from typing import Any

from plugins.connections._common.worker_rpc import (
    build_worker_http,
    dump_contact,
    dump_event,
    dump_observation,
    dump_receipt,
    dump_todo,
    ephemeral_grant_source,
    load_event_draft,
    load_event_patch,
    load_invitation,
    load_invite_response,
    load_outbound_mail,
    load_todo_draft,
    load_todo_patch,
    parse_dt,
    serve_stdio,
    utc_now,
    worker_scope,
)
from plugins.connections.google.client import GOOGLE_HOSTS
from plugins.connections.google.invites import GoogleInvites
from plugins.connections.google.mail_send import GoogleMailSender
from plugins.connections.google.sources import (
    GoogleCalendar,
    GoogleContacts,
    GoogleDocs,
    GoogleMail,
    GoogleTasks,
)
from server.kernel.errors import InvalidRequestError


async def _dispatch_calendar(
    method: str,
    args: dict[str, Any],
    http: Any,
    grants: Any,
    scope: Any,
) -> dict[str, Any] | None:
    """处理 Google 日历读写；不匹配返回 ``None``。"""
    if method == "calendar.list_events":
        events = await GoogleCalendar(http, grants, clock=utc_now).list_events(
            scope, start=parse_dt(args["start"]), end=parse_dt(args["end"])
        )
        return {"items": [dump_event(item) for item in events]}
    if method == "calendar.get_event":
        ev = await GoogleCalendar(http, grants, clock=utc_now).get_event(scope, str(args["external_id"]))
        return {"item": dump_event(ev) if ev is not None else None}
    if method == "calendar.create_event":
        ev = await GoogleCalendar(http, grants, clock=utc_now).create_event(
            scope, load_event_draft(args["draft"])
        )
        return {"item": dump_event(ev)}
    if method == "calendar.update_event":
        ev = await GoogleCalendar(http, grants, clock=utc_now).update_event(
            scope, str(args["external_id"]), load_event_patch(args["patch"])
        )
        return {"item": dump_event(ev)}
    if method == "calendar.delete_event":
        await GoogleCalendar(http, grants, clock=utc_now).delete_event(scope, str(args["external_id"]))
        return {"ok": True}
    return None


async def _dispatch_todos(
    method: str,
    args: dict[str, Any],
    http: Any,
    grants: Any,
    scope: Any,
) -> dict[str, Any] | None:
    """处理 Google 待办读写；不匹配返回 ``None``。"""
    if method == "todo.list_todos":
        todos = await GoogleTasks(http, grants, clock=utc_now).list_todos(
            scope, include_done=bool(args.get("include_done", False))
        )
        return {"items": [dump_todo(item) for item in todos]}
    if method == "todo.create_todo":
        todo = await GoogleTasks(http, grants, clock=utc_now).create_todo(
            scope, load_todo_draft(args["draft"])
        )
        return {"item": dump_todo(todo)}
    if method == "todo.update_todo":
        todo = await GoogleTasks(http, grants, clock=utc_now).update_todo(
            scope, str(args["external_id"]), load_todo_patch(args["patch"])
        )
        return {"item": dump_todo(todo)}
    if method == "todo.complete_todo":
        todo = await GoogleTasks(http, grants, clock=utc_now).complete_todo(scope, str(args["external_id"]))
        return {"item": dump_todo(todo)}
    if method == "todo.delete_todo":
        await GoogleTasks(http, grants, clock=utc_now).delete_todo(scope, str(args["external_id"]))
        return {"ok": True}
    return None


async def _dispatch_info(
    method: str,
    args: dict[str, Any],
    http: Any,
    grants: Any,
    scope: Any,
) -> dict[str, Any] | None:
    """处理通讯录、邮件与文档只读检索；不匹配返回 ``None``。"""
    if method == "contact.list_contacts":
        contacts = await GoogleContacts(http, grants, clock=utc_now).list_contacts(
            scope, query=args.get("query"), limit=int(args.get("limit", 100))
        )
        return {"items": [dump_contact(c) for c in contacts]}
    if method == "contact.get_contact":
        contact = await GoogleContacts(http, grants, clock=utc_now).get_contact(scope, str(args["external_id"]))
        return {"item": dump_contact(contact) if contact is not None else None}
    if method == "mail.search":
        obs = await GoogleMail(http, grants, clock=utc_now).search(
            scope, str(args["query"]), limit=int(args.get("limit", 20))
        )
        return {"items": [dump_observation(o) for o in obs]}
    if method == "mail.get_summary":
        obs_one = await GoogleMail(http, grants, clock=utc_now).get_summary(scope, str(args["external_id"]))
        return {"item": dump_observation(obs_one)}
    if method == "doc.search":
        docs = await GoogleDocs(http, grants, clock=utc_now).search(
            scope, str(args["query"]), limit=int(args.get("limit", 20))
        )
        return {"items": [dump_observation(o) for o in docs]}
    if method == "doc.get_summary":
        doc_one = await GoogleDocs(http, grants, clock=utc_now).get_summary(scope, str(args["external_id"]))
        return {"item": dump_observation(doc_one)}
    return None


async def _dispatch_send(
    method: str,
    args: dict[str, Any],
    http: Any,
    grants: Any,
    scope: Any,
) -> dict[str, Any]:
    """处理第二版发信与日历邀请。"""
    if method == "mail_send.send":
        receipt = await GoogleMailSender(http, grants, clock=utc_now).send(
            scope, load_outbound_mail(args["mail"]), idempotency_key=str(args["idempotency_key"])
        )
        return {"receipt": dump_receipt(receipt)}
    if method == "calendar_invite.send":
        receipt = await GoogleInvites(http, grants, clock=utc_now).send(
            scope, load_invitation(args["invitation"]), idempotency_key=str(args["idempotency_key"])
        )
        return {"receipt": dump_receipt(receipt)}
    if method == "calendar_invite.cancel":
        receipt = await GoogleInvites(http, grants, clock=utc_now).cancel(
            scope, str(args["external_id"]), idempotency_key=str(args["idempotency_key"])
        )
        return {"receipt": dump_receipt(receipt)}
    if method == "calendar_invite.respond":
        receipt = await GoogleInvites(http, grants, clock=utc_now).respond(
            scope, load_invite_response(args["response"]), idempotency_key=str(args["idempotency_key"])
        )
        return {"receipt": dump_receipt(receipt)}
    raise InvalidRequestError(f"Google worker 不支持的方法：{method}")


async def handle_request(method: str, params: dict[str, Any]) -> dict[str, Any]:
    """分派单次 Google worker RPC 请求。"""
    if method == "health":
        return {"ok": True, "provider": "google"}
    raw_args = params.get("args")
    args: dict[str, Any] = raw_args if isinstance(raw_args, dict) else {}
    raw_auth = params.get("auth")
    auth: dict[str, Any] = raw_auth if isinstance(raw_auth, dict) else {}
    base_url = params.get("base_url_override")
    grants = ephemeral_grant_source(auth)
    scope = worker_scope(str(auth.get("owner_id") or "own_worker"))
    async with build_worker_http(GOOGLE_HOSTS, base_url_override=base_url) as http:
        for handler in (_dispatch_calendar, _dispatch_todos, _dispatch_info):
            res = await handler(method, args, http, grants, scope)
            if res is not None:
                return res
        return await _dispatch_send(method, args, http, grants, scope)


def main() -> None:
    """Google worker 子进程入口。"""
    asyncio.run(serve_stdio(handle_request))


if __name__ == "__main__":
    main()
