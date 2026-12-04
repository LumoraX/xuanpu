"""假服务：一场对话（发消息、翻页、搜索）、事件流、舞台与概览。

发消息先等 ``ack_delay``，回 ``state="working"`` 与服务端写好的回执；再过 ``reply_delay`` 把回复
写进对话，并往流里推 ``JobStarted``、``JobAccepted``、``ReplySent``、``CommissionClosed``。
同一 ``request_id`` 重发（包括第一次还没回来时）回同一份回执。
"""

from __future__ import annotations

import asyncio
import copy
import json
from typing import TYPE_CHECKING, Any

from starlette.datastructures import UploadFile
from starlette.responses import JSONResponse, Response, StreamingResponse
from starlette.routing import Route

from tests.web.v1._mock_state import MockError, mock_of

if TYPE_CHECKING:
    from collections.abc import AsyncIterator

    from starlette.requests import Request

    from tests.web.v1._mock_state import MockState

MAX_FILES = 8
MAX_FILE_BYTES = 25 * 1024 * 1024
PAGE_LIMIT_MAX = 200
STAGE_RECENT = 50
DISCONNECT_POLL = 1.0
"""流在空闲时至少每隔这么久看一眼客户端是否已断开。"""

WORDS: dict[str, dict[str, str]] = {
    "zh": {"working": "收到，我在办「{brief}」，办好了第一时间告诉你。",
           "done": "「{brief}」办好了，成果在下面的卡片里。",
           "result": "{brief}：成果", "closed": "办完了：{brief}"},
    "en": {"working": "Got it. I'm on \"{brief}\" and will tell you as soon as it's done.",
           "done": "\"{brief}\" is done. The result is in the card below.",
           "result": "{brief}: result", "closed": "Done: {brief}"},
}
"""假服务替管家写的几句话（真服务由管家写；页面只照抄服务端给的文字）。"""


def _message(state: MockState, role: str, text: str, **extra: Any) -> dict[str, Any]:
    """造一条对话消息（时间取假时钟）。"""
    message = {"id": state.next_id("m-live"), "role": role, "text": text,
               "at": state.clock.stamp(), "attachments": [], "commission_ids": [], "cards": []}
    message.update(extra)
    return message


async def _attachments(state: MockState, uploads: list[UploadFile]) -> list[dict[str, Any]]:
    """把上传的文件存进内存，交回附件描述；超过个数或大小 422。"""
    if len(uploads) > MAX_FILES:
        raise MockError(422, "too_many_files", f"at most {MAX_FILES} files")
    result = []
    for upload in uploads:
        content = await upload.read()
        if len(content) > MAX_FILE_BYTES:
            raise MockError(422, "file_too_large", f"{upload.filename} is over 25 MB")
        file_id = state.next_id("file")
        content_type = upload.content_type or "application/octet-stream"
        name = upload.filename or file_id
        state.files[file_id] = {"name": name, "content_type": content_type,
                                "versions": {"1": content}}
        result.append({"id": file_id, "name": name, "content_type": content_type,
                       "size": len(content)})
    return result


async def _finish(state: MockState, locale: str, owner_id: str, commission_id: str,
                  brief: str) -> None:
    """``reply_delay`` 之后：匠人交成果、管家回复带成果卡、委托收口，事件依次进流。"""
    await asyncio.sleep(state.config.reply_delay)
    words = WORDS[locale]
    job = state.next_id("job")
    state.emit("workshop.JobStarted", {"job_id": job, "commission_id": commission_id},
               actor=("artisan", "artisan-writer"), commission_id=commission_id, locale=locale)
    artifact_id, file_id = state.next_id("art"), state.next_id("file")
    name = words["result"].format(brief=brief[:40])
    body = f"# {name}\n".encode()
    state.files[file_id] = {"name": f"{artifact_id}.md", "content_type": "text/markdown",
                            "versions": {"1": body}}
    state.data["artifacts"]["artifacts"].append({
        "id": artifact_id, "file_id": file_id, "version": 1, "name": f"{artifact_id}.md",
        "content_type": "text/markdown", "job_id": job, "commission_id": commission_id,
        "artisan_id": "artisan-writer", "created_at": state.clock.stamp(),
        "versions": [{"version": 1, "name": f"{artifact_id}.md", "content_type": "text/markdown",
                      "size": len(body)}]})
    state.emit("workshop.JobAccepted", {"job_id": job, "commission_id": commission_id,
                                        "artifact_ids": [artifact_id]},
               actor=("artisan", "artisan-writer"), commission_id=commission_id, locale=locale)
    reply = _message(state, "butler", words["done"].format(brief=brief),
                     commission_ids=[commission_id],
                     cards=[{"kind": "result", "title": name, "artifact_ids": [artifact_id]}])
    state.messages.append(reply)
    state.emit("steward.ReplySent", {"message_id": reply["id"], "reply_to": owner_id,
                                     "card_kinds": ["result"], "asks_owner": False,
                                     "proactive": False},
               actor=("butler", "butler"), commission_id=commission_id, locale=locale)
    state.emit("steward.CommissionClosed", {
        "commission_id": commission_id, "outcome": "done",
        "summary": words["closed"].format(brief=brief), "at": state.clock.stamp()},
        actor=("butler", "butler"), commission_id=commission_id, locale=locale)


async def _receipt(state: MockState, locale: str, text: str,
                   uploads: list[UploadFile]) -> dict[str, Any]:
    """等 ``ack_delay`` 后写下主人原话与「在办」回执，安排后续回复。"""
    attachments = await _attachments(state, uploads)
    await asyncio.sleep(state.config.ack_delay)
    commission_id = state.next_id("c-live")
    brief = " ".join(text.split())[:60] or attachments[0]["name"]
    owner = _message(state, "owner", text, attachments=attachments,
                     commission_ids=[commission_id])
    reply = _message(state, "butler", WORDS[locale]["working"].format(brief=brief),
                     commission_ids=[commission_id])
    state.messages.extend([owner, reply])
    state.emit("steward.CommissionOpened", {
        "commission_id": commission_id, "brief": brief, "source_message_id": owner["id"],
        "at": owner["at"]}, actor=("butler", "butler"), commission_id=commission_id,
        locale=locale)
    state.spawn(_finish(state, locale, owner["id"], commission_id, brief))
    return {"owner_message": owner, "reply": reply, "state": "working"}


async def post_message(request: Request) -> Response:
    """发一句话（multipart）：``request_id`` 必填；文字与文件至少有一样。"""
    state = mock_of(request)
    locale = state.locale(request)
    if not request.headers.get("content-type", "").startswith("multipart/form-data"):
        raise MockError(400, "invalid_request", "use multipart/form-data")
    form = await request.form(max_files=MAX_FILES + 8)
    request_id = form.get("request_id")
    if not isinstance(request_id, str) or not request_id:
        raise MockError(400, "invalid_request", "request_id is required")
    known = state.receipts.get(request_id)
    if known is not None:
        return JSONResponse(await asyncio.shield(known))
    raw_text = form.get("text")
    text = raw_text if isinstance(raw_text, str) else ""
    uploads = [item for key in ("files", "files[]") for item in form.getlist(key)
               if isinstance(item, UploadFile)]
    if not text.strip() and not uploads:
        raise MockError(400, "invalid_request", "text or files required")
    future: asyncio.Future[dict[str, Any]] = asyncio.get_running_loop().create_future()
    state.receipts[request_id] = future
    try:
        receipt = await _receipt(state, locale, text, uploads)
    except BaseException as exc:
        # 没办成：撤掉登记，让同一 request_id 能重试；等着的重发拿到同一个错误
        state.receipts.pop(request_id, None)
        if isinstance(exc, Exception):
            future.set_exception(exc)
            future.exception()  # 标记已取过，免得没人等时报「异常没人取」
        else:
            future.cancel()
        raise
    future.set_result(receipt)
    return JSONResponse(receipt)


def _limit(request: Request, default: int = 50) -> int:
    """解析 ``limit``：1 到 ``PAGE_LIMIT_MAX``，不合法 400。"""
    raw = request.query_params.get("limit", str(default))
    if not raw.isdigit() or not 1 <= int(raw) <= PAGE_LIMIT_MAX:
        raise MockError(400, "invalid_request", "limit must be 1..200")
    return int(raw)


async def list_messages(request: Request) -> Response:
    """翻历史：不带 ``before`` 给最新一页；页内旧→新；``before`` 不认识 404。"""
    state = mock_of(request)
    state.me(request)
    limit = _limit(request)
    before = request.query_params.get("before")
    end = len(state.messages)
    if before:
        end = next((i for i, m in enumerate(state.messages) if m["id"] == before), -1)
        if end < 0:
            raise MockError(404, "not_found", f"message {before} not found")
    start = max(0, end - limit)
    items = state.messages[start:end]
    return JSONResponse({"items": items, "next_before": items[0]["id"] if items and start > 0 else None})


async def search_messages(request: Request) -> Response:
    """搜索：不分大小写的子串匹配，旧→新，至多 50 条（最近的 50 条）。"""
    state = mock_of(request)
    state.me(request)
    query = request.query_params.get("q", "").strip().lower()
    if not query:
        raise MockError(400, "invalid_request", "q is required")
    hits = [m for m in state.messages if query in m["text"].lower()]
    return JSONResponse({"items": hits[-50:]})


def _cursor(raw: str | None, name: str) -> int:
    """游标：没给是 0，非负整数以外 400。"""
    if raw is None or raw == "":
        return 0
    if not raw.strip().isdigit():
        raise MockError(400, "invalid_request", f"{name} must be a non-negative integer")
    return int(raw.strip())


def _frame(event: dict[str, Any]) -> bytes:
    """一条事件的 SSE 帧（与 ``server/api/sse.py`` 同样写法）。"""
    data = json.dumps(event, ensure_ascii=False)
    return f"event: {event['type']}\nid: {event['seq']}\ndata: {data}\n\n".encode()


async def _frames(state: MockState, request: Request, start: int) -> AsyncIterator[bytes]:
    """推完已有事件后挂着等新事件；空闲发保活；客户端断开或空闲到 ``stream_idle_exit`` 就收。"""
    loop = asyncio.get_running_loop()
    cursor, last_event, last_beat = start, loop.time(), loop.time()
    while True:
        waiter = state.log.waiter()
        batch = state.log.after(cursor)
        for event in batch:
            yield _frame(event)
            cursor = event["seq"]
        now = loop.time()
        if batch:
            last_event = now
            continue
        idle_exit = state.config.stream_idle_exit
        if idle_exit is not None and now - last_event >= idle_exit:
            return
        if now - last_beat >= state.config.keepalive:
            yield b": keepalive\n\n"
            last_beat = now
        if await request.is_disconnected():
            return
        timeout = min(state.config.keepalive - (now - last_beat), DISCONNECT_POLL)
        if idle_exit is not None:
            timeout = min(timeout, idle_exit - (now - last_event))
        try:
            await asyncio.wait_for(waiter.wait(), timeout=max(timeout, 0.01))
        except TimeoutError:
            continue


async def stream(request: Request) -> Response:
    """事件流：起点是 ``max(after_seq, Last-Event-ID)``。"""
    state = mock_of(request)
    state.me(request)
    start = max(_cursor(request.query_params.get("after_seq"), "after_seq"),
                _cursor(request.headers.get("Last-Event-ID"), "Last-Event-ID"))
    return StreamingResponse(_frames(state, request, start), media_type="text/event-stream",
                             headers={"Cache-Control": "no-cache", "X-Accel-Buffering": "no"})


async def stage(request: Request) -> Response:
    """舞台：不带 ``after_seq`` 给最近一批，带了给其后的全部。"""
    state = mock_of(request)
    state.me(request)
    raw = request.query_params.get("after_seq")
    events = state.log.events if raw in (None, "") else state.log.after(_cursor(raw, "after_seq"))
    staged = [e["stage"] for e in events if e["stage"] is not None]
    if raw in (None, ""):
        staged = staged[-STAGE_RECENT:]
    return JSONResponse({"events": staged, "last_seq": state.log.last_seq})


async def overview(request: Request) -> Response:
    """概览：「等我」里的拍板项跟着还没定的事走；可切成通知块取不到的样子。"""
    state = mock_of(request)
    state.me(request)
    name = "overview-unavailable" if state.config.overview == "unavailable" else "overview"
    body = copy.deepcopy(state.data[name])
    titles = {item["ref"]: item for item in body["waiting"] if item["kind"] == "decision"}
    others = [item for item in body["waiting"] if item["kind"] != "decision"]
    pending = state.data["queries"]["governance.pending_decisions"]["decisions"]
    decisions = [titles.get(d["decision_id"]) or {
        "id": f"decision:{d['decision_id']}", "kind": "decision", "title": d["summary"],
        "due_at": d["created_at"], "ref": d["decision_id"]} for d in pending]
    body["waiting"] = decisions + others
    return JSONResponse(body)


def routes() -> list[Route]:
    """这一组的路由。"""
    return [
        Route("/v2/conversation/messages", post_message, methods=["POST"]),
        Route("/v2/conversation/messages", list_messages, methods=["GET"]),
        Route("/v2/conversation/search", search_messages, methods=["GET"]),
        Route("/v2/stream", stream, methods=["GET"]),
        Route("/v2/stage", stage, methods=["GET"]),
        Route("/v2/overview", overview, methods=["GET"]),
    ]
