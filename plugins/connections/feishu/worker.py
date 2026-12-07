"""飞书进程外连接器 worker（M2；stdio JSON-RPC 2.0）。

长期刷新令牌不进入本进程，每次调用由内核按次传入短期访问令牌，调用结束即释放。
"""

from __future__ import annotations

import asyncio
from typing import Any

from plugins.connections._common.oauth import OAuthApp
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
    load_outbound_message,
    load_todo_draft,
    load_todo_patch,
    parse_dt,
    serve_stdio,
    utc_now,
    worker_scope,
)
from plugins.connections.feishu.client import FEISHU_HOSTS
from plugins.connections.feishu.invites import FeishuInvites
from plugins.connections.feishu.send import FeishuMailSender, FeishuMessageSender
from plugins.connections.feishu.sources import (
    FeishuCalendar,
    FeishuContacts,
    FeishuDocs,
    FeishuMail,
    FeishuMessages,
    FeishuSelfMessenger,
    FeishuTasks,
)
from server.kernel.errors import InvalidRequestError


async def _dispatch_calendar(
    method: str,
    args: dict[str, Any],
    http: Any,
    grants: Any,
    scope: Any,
) -> dict[str, Any] | None:
    """处理飞书日历读写；不匹配返回 ``None``。"""
    if method == "calendar.list_events":
        events = await FeishuCalendar(http, grants, clock=utc_now).list_events(
            scope, start=parse_dt(args["start"]), end=parse_dt(args["end"])
        )
        return {"items": [dump_event(item) for item in events]}
    if method == "calendar.get_event":
        ev = await FeishuCalendar(http, grants, clock=utc_now).get_event(scope, str(args["external_id"]))
        return {"item": dump_event(ev) if ev is not None else None}
    if method == "calendar.create_event":
        ev = await FeishuCalendar(http, grants, clock=utc_now).create_event(
            scope, load_event_draft(args["draft"])
        )
        return {"item": dump_event(ev)}
    if method == "calendar.update_event":
        ev = await FeishuCalendar(http, grants, clock=utc_now).update_event(
            scope, str(args["external_id"]), load_event_patch(args["patch"])
        )
        return {"item": dump_event(ev)}
    if method == "calendar.delete_event":
        await FeishuCalendar(http, grants, clock=utc_now).delete_event(scope, str(args["external_id"]))
        return {"ok": True}
    return None


async def _dispatch_todos(
    method: str,
    args: dict[str, Any],
    http: Any,
    grants: Any,
    scope: Any,
) -> dict[str, Any] | None:
    """处理飞书待办读写；不匹配返回 ``None``。"""
    if method == "todo.list_todos":
        todos = await FeishuTasks(http, grants, clock=utc_now).list_todos(
            scope, include_done=bool(args.get("include_done", False))
        )
        return {"items": [dump_todo(item) for item in todos]}
    if method == "todo.create_todo":
        todo = await FeishuTasks(http, grants, clock=utc_now).create_todo(
            scope, load_todo_draft(args["draft"])
        )
        return {"item": dump_todo(todo)}
    if method == "todo.update_todo":
        todo = await FeishuTasks(http, grants, clock=utc_now).update_todo(
            scope, str(args["external_id"]), load_todo_patch(args["patch"])
        )
        return {"item": dump_todo(todo)}
    if method == "todo.complete_todo":
        todo = await FeishuTasks(http, grants, clock=utc_now).complete_todo(scope, str(args["external_id"]))
        return {"item": dump_todo(todo)}
    if method == "todo.delete_todo":
        await FeishuTasks(http, grants, clock=utc_now).delete_todo(scope, str(args["external_id"]))
        return {"ok": True}
    return None


async def _dispatch_reads(
    method: str,
    args: dict[str, Any],
    http: Any,
    grants: Any,
    scope: Any,
) -> dict[str, Any] | None:
    """处理通讯录、邮件、文档与消息读取。"""
    if method == "contact.list_contacts":
        contacts = await FeishuContacts(http, grants, clock=utc_now).list_contacts(
            scope, query=args.get("query"), limit=int(args.get("limit", 100))
        )
        return {"items": [dump_contact(c) for c in contacts]}
    if method == "contact.get_contact":
        contact = await FeishuContacts(http, grants, clock=utc_now).get_contact(scope, str(args["external_id"]))
        return {"item": dump_contact(contact) if contact is not None else None}
    if method == "mail.search":
        obs = await FeishuMail(http, grants, clock=utc_now).search(
            scope, str(args["query"]), limit=int(args.get("limit", 20))
        )
        return {"items": [dump_observation(o) for o in obs]}
    if method == "mail.get_summary":
        obs_one = await FeishuMail(http, grants, clock=utc_now).get_summary(scope, str(args["external_id"]))
        return {"item": dump_observation(obs_one)}
    if method == "doc.search":
        docs = await FeishuDocs(http, grants, clock=utc_now).search(
            scope, str(args["query"]), limit=int(args.get("limit", 20))
        )
        return {"items": [dump_observation(o) for o in docs]}
    if method == "doc.get_summary":
        doc_one = await FeishuDocs(http, grants, clock=utc_now).get_summary(scope, str(args["external_id"]))
        return {"item": dump_observation(doc_one)}
    if method == "message.list_recent":
        msgs = await FeishuMessages(http, grants, clock=utc_now).list_recent(
            scope, since=parse_dt(args["since"]), limit=int(args.get("limit", 50))
        )
        return {"items": [dump_observation(o) for o in msgs]}
    if method == "message.get_summary":
        msg_one = await FeishuMessages(http, grants, clock=utc_now).get_summary(scope, str(args["external_id"]))
        return {"item": dump_observation(msg_one)}
    return None


async def _dispatch_send(
    method: str,
    args: dict[str, Any],
    auth: dict[str, Any],
    http: Any,
    grants: Any,
    scope: Any,
) -> dict[str, Any]:
    """处理发给自己以及第二版对外发信、发消息、发/回邀请。"""
    if method == "self_message.send_to_self":
        app_raw = auth.get("app") or {}

        async def _app() -> OAuthApp:
            return OAuthApp(
                client_id=str(app_raw.get("client_id") or ""),
                client_secret=str(app_raw.get("client_secret") or ""),
                redirect_uri=str(app_raw.get("redirect_uri") or ""),
            )

        msg_id = await FeishuSelfMessenger(http, grants, _app, clock=utc_now).send_to_self(
            scope, str(args["text"])
        )
        return {"message_id": msg_id}
    if method == "mail_send.send":
        receipt = await FeishuMailSender(http, grants, clock=utc_now).send(
            scope, load_outbound_mail(args["mail"]), idempotency_key=str(args["idempotency_key"])
        )
        return {"receipt": dump_receipt(receipt)}
    if method == "message_send.send":
        receipt = await FeishuMessageSender(http, grants, clock=utc_now).send(
            scope, load_outbound_message(args["message"]), idempotency_key=str(args["idempotency_key"])
        )
        return {"receipt": dump_receipt(receipt)}
    if method == "calendar_invite.send":
        receipt = await FeishuInvites(http, grants, clock=utc_now).send(
            scope, load_invitation(args["invitation"]), idempotency_key=str(args["idempotency_key"])
        )
        return {"receipt": dump_receipt(receipt)}
    if method == "calendar_invite.cancel":
        receipt = await FeishuInvites(http, grants, clock=utc_now).cancel(
            scope, str(args["external_id"]), idempotency_key=str(args["idempotency_key"])
        )
        return {"receipt": dump_receipt(receipt)}
    if method == "calendar_invite.respond":
        receipt = await FeishuInvites(http, grants, clock=utc_now).respond(
            scope, load_invite_response(args["response"]), idempotency_key=str(args["idempotency_key"])
        )
        return {"receipt": dump_receipt(receipt)}
    raise InvalidRequestError(f"飞书 worker 不支持的方法：{method}")


async def handle_request(method: str, params: dict[str, Any]) -> dict[str, Any]:
    """分派单次飞书 worker RPC 请求。"""
    if method == "health":
        return {"ok": True, "provider": "feishu"}
    raw_args = params.get("args")
    args: dict[str, Any] = raw_args if isinstance(raw_args, dict) else {}
    raw_auth = params.get("auth")
    auth: dict[str, Any] = raw_auth if isinstance(raw_auth, dict) else {}
    base_url = params.get("base_url_override")
    grants = ephemeral_grant_source(auth)
    scope = worker_scope(str(auth.get("owner_id") or "own_worker"))
    async with build_worker_http(FEISHU_HOSTS, base_url_override=base_url) as http:
        for handler in (_dispatch_calendar, _dispatch_todos, _dispatch_reads):
            res = await handler(method, args, http, grants, scope)
            if res is not None:
                return res
        return await _dispatch_send(method, args, auth, http, grants, scope)


def main() -> None:
    """飞书 worker 子进程入口。"""
    asyncio.run(serve_stdio(handle_request))


if __name__ == "__main__":
    main()
