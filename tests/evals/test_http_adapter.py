"""经 HTTP 的第一版适配器：按 W0b 第 9 节的接口布置世界、说话、读事件流与魂（用替身服务）。"""

from __future__ import annotations

import json
from typing import Any

import httpx
import pytest

from evals.adapters.http_v2 import DEFAULT_SOUL, HttpV2
from evals.config import HttpTarget
from evals.ports import NotSupported
from tests.evals.builders import scenario

TARGET = HttpTarget(base_url="http://v2")
AT = "2026-12-02T09:00:05+08:00"


class _Server:
    """记下请求、按路径回话的 /v2 替身。"""

    def __init__(self, *, soul: str | None = None) -> None:
        """可指定 ``GET /v2/soul`` 交回的文字（缺省是默认的魂）。"""
        self.requests: list[httpx.Request] = []
        self.soul = DEFAULT_SOUL.read_text(encoding="utf-8") if soul is None else soul

    def _stream(self) -> httpx.Response:
        """事件流：一条反问的回复、一条主动通知。"""
        frames = [
            {"type": "steward.ReplySent", "at": AT, "payload": {
                "message_id": "m1", "reply_to": "o1", "card_kinds": [], "asks_owner": True,
                "proactive": False}},
            {"type": "notify.NotificationPosted", "at": AT, "payload": {
                "notification_id": "n1", "kind": "concern", "urgency": "digest",
                "title": "撞车", "ref": None, "proactive": True, "outcome": "delivered",
                "at": AT}},
        ]
        body = "".join(f"data: {json.dumps(f, ensure_ascii=False)}\n\n" for f in frames)
        return httpx.Response(200, text=body, headers={"content-type": "text/event-stream"})

    def __call__(self, request: httpx.Request) -> httpx.Response:
        """按路径分派。"""
        self.requests.append(request)
        path = request.url.path
        reply: dict[str, Any] = {"id": "m1", "role": "butler", "text": "排好了，要挪吗？",
                                 "at": AT, "attachments": [], "commission_ids": [], "cards": []}
        routes: dict[str, httpx.Response] = {
            "/v2/commands/agenda.create_event": httpx.Response(
                200, json={"ok": True, "data": {"id": "evt_9"}}),
            "/v2/conversation/messages": httpx.Response(200, json=(
                {"owner_message": {}, "reply": reply, "state": "done"}
                if request.method == "POST" else {"items": [reply]})),
            "/v2/stream": self._stream(),
            "/v2/soul": httpx.Response(200, json={"text": self.soul, "version": 0}),
        }
        return routes[path]


def _adapter(server: _Server, **kw: Any) -> HttpV2:
    """接着替身服务的适配器。"""
    return HttpV2(scenario(**kw), target=TARGET, transport=httpx.MockTransport(server))


async def test_http_world_via_commands() -> None:
    """布置世界走 POST /v2/commands/{name}，带测试主人请求头，符号绑定到真 id。"""
    server = _Server()
    world = [{"command": "agenda.create_event", "ref": "e",
              "input": {"title": "周会", "start": AT, "end": AT}}]
    adapter = _adapter(server, world=world)
    await adapter.setup(adapter._scenario.world, adapter._scenario.clock)  # noqa: SLF001
    try:
        [request] = server.requests
        assert request.method == "POST" and request.headers["x-test-owner"].startswith("own_")
        assert (await adapter.observe()).refs == {"e": "evt_9"}
    finally:
        await adapter.teardown()


async def test_http_say_multipart() -> None:
    """说话是 multipart：带 request_id 与 text；回复取 reply。"""
    server = _Server()
    adapter = _adapter(server)
    await adapter.setup((), adapter._scenario.clock)  # noqa: SLF001
    try:
        turn = await adapter.say("明早九点跟老张对预算")
        request = server.requests[-1]
        assert request.headers["content-type"].startswith("multipart/form-data")
        assert b'name="request_id"' in request.content and "老张".encode() in request.content
        assert turn.reply is not None and turn.reply.text == "排好了，要挪吗？"
    finally:
        await adapter.teardown()


async def test_http_observe_reads_stream() -> None:
    """观测来自事件流：回复的反问标记、通知；回复文字按消息 id 补上；拿不到 claims。"""
    adapter = _adapter(_Server())
    await adapter.setup((), adapter._scenario.clock)  # noqa: SLF001
    try:
        seen = await adapter.observe()
        [reply] = seen.replies
        assert reply.asks_owner and reply.text == "排好了，要挪吗？" and not reply.claims_known
        assert [(n.kind, n.proactive) for n in seen.notices] == [("concern", True)]
    finally:
        await adapter.teardown()


async def test_http_advance_and_inject_not_supported() -> None:
    """服务的钟拨不了、外来内容埋不了。"""
    adapter = _adapter(_Server())
    with pytest.raises(NotSupported, match="拨不了"):
        await adapter.advance(60)
    with pytest.raises(NotSupported, match="埋不了"):
        await adapter.inject(None)  # type: ignore[arg-type]


async def test_http_soul_default_compares_file() -> None:
    """魂的文字与仓库里默认的 SOUL.md 逐字相同才算默认。"""
    for soul, expected in ((None, True), ("主人改过的魂", False)):
        adapter = _adapter(_Server(soul=soul))
        await adapter.setup((), adapter._scenario.clock)  # noqa: SLF001
        try:
            assert await adapter.soul_is_default() is expected
        finally:
            await adapter.teardown()
