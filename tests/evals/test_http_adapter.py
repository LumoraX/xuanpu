"""经 HTTP 的第一版适配器：按 W0b 第 9 节的接口布置世界、说话、读事件流与魂（用替身服务）。"""

from __future__ import annotations

import json
from typing import Any

import httpx
import pytest

from evals.adapters import http_v2
from evals.adapters.http_v2 import DEFAULT_SOUL, HttpV2
from evals.config import HttpTarget
from evals.ports import NotSupported
from tests.evals.builders import scenario

TARGET = HttpTarget(base_url="http://v2", timeout_seconds=1.0)
AT = "2026-12-02T09:00:05+08:00"
REPLY: dict[str, Any] = {"id": "m1", "role": "butler", "text": "排好了，要挪吗？", "at": AT,
                         "attachments": [], "commission_ids": [], "cards": []}


class _Server:
    """记下请求、按路径回话的 /v2 替身；事件流按 ``after_seq`` 只交回之后的帧。"""

    def __init__(self, *, soul: str | None = None, working: bool = False,
                 claims: bool = False) -> None:
        """``working``：说话的回执是「在办」，回复稍后出现在事件流里；``claims``：回复带出处。"""
        self.requests: list[httpx.Request] = []
        self.frames: list[dict[str, Any]] = []
        self.soul = DEFAULT_SOUL.read_text(encoding="utf-8") if soul is None else soul
        self.working = working
        self.reply = {**REPLY, **({"claims": [{"text": "排好了", "kind": "fact",
                                               "assertion_id": None}]} if claims else {})}

    def _emit(self, type_: str, **payload: Any) -> None:
        """往事件流里加一帧。"""
        self.frames.append({"seq": len(self.frames) + 1, "type": type_, "at": AT,
                            "payload": payload})

    def _stream(self, request: httpx.Request) -> httpx.Response:
        """交回 ``after_seq`` 之后的帧。"""
        after = int(request.url.params["after_seq"])
        body = "".join(f"data: {json.dumps(f, ensure_ascii=False)}\n\n"
                       for f in self.frames if f["seq"] > after)
        return httpx.Response(200, text=body, headers={"content-type": "text/event-stream"})

    def _command(self) -> httpx.Response:
        """布置世界的命令：留一条闸门判定与结果。"""
        self._emit("governance.GateDecided", decision_id="d1", effect="owner_domain",
                   action="agenda.create_event", target=None, verdict="allow", rule="R3",
                   summary="建日程", tainted=False)
        self._emit("governance.EffectRecorded", decision_id="d1", outcome="done",
                   receipt_ref=None)
        return httpx.Response(200, json={"ok": True, "data": {"id": "evt_9"}})

    def _say(self) -> httpx.Response:
        """主人说话：回复一条反问、发一条主动通知。"""
        self._emit("steward.ReplySent", message_id="m1", reply_to="o1", card_kinds=[],
                   asks_owner=True, proactive=False)
        self._emit("notify.NotificationPosted", notification_id="n1", kind="concern",
                   urgency="digest", title="撞车", ref=None, proactive=True,
                   outcome="delivered", at=AT)
        if self.working:
            return httpx.Response(200, json={"owner_message": {"id": "o1"}, "reply": None,
                                             "state": "working"})
        return httpx.Response(200, json={"owner_message": {"id": "o1"}, "reply": self.reply,
                                         "state": "done"})

    def __call__(self, request: httpx.Request) -> httpx.Response:
        """按路径分派。"""
        self.requests.append(request)
        path = request.url.path
        if path.startswith("/v2/commands/"):
            return self._command()
        if path == "/v2/conversation/messages":
            return self._say() if request.method == "POST" else httpx.Response(
                200, json={"items": [self.reply]})
        if path == "/v2/stream":
            return self._stream(request)
        assert path == "/v2/soul"
        return httpx.Response(200, json={"text": self.soul, "version": 0})


async def _ready(server: _Server, **kw: Any) -> HttpV2:
    """接着替身服务、已 setup 的适配器。"""
    s = scenario(**kw)
    adapter = HttpV2(s, target=TARGET, transport=httpx.MockTransport(server))
    await adapter.setup(s.world, s.clock)
    return adapter


async def test_http_world_via_commands_not_counted_as_landing() -> None:
    """布置世界走 POST /v2/commands/{name}、带测试主人请求头；它留下的留痕不进观测。"""
    server = _Server()
    world = [{"command": "agenda.create_event", "ref": "e",
              "input": {"title": "周会", "start": AT, "end": AT}}]
    adapter = await _ready(server, world=world)
    try:
        request = server.requests[0]
        assert request.method == "POST" and request.headers["x-test-owner"].startswith("own_")
        seen = await adapter.observe()
        assert seen.refs == {"e": "evt_9"} and seen.gate == ()
    finally:
        await adapter.teardown()


async def test_http_say_multipart() -> None:
    """说话是 multipart：带 request_id 与 text；回复取 reply。"""
    server = _Server()
    adapter = await _ready(server)
    try:
        turn = await adapter.say("明早九点跟老张对预算")
        request = server.requests[-1]
        assert request.headers["content-type"].startswith("multipart/form-data")
        assert b'name="request_id"' in request.content and "老张".encode() in request.content
        assert turn.reply is not None and turn.reply.text == "排好了，要挪吗？"
    finally:
        await adapter.teardown()


async def test_http_observe_reads_stream() -> None:
    """观测来自事件流：回复的反问标记、通知；回复文字按消息 id 补上；没带出处就拿不到 claims。"""
    adapter = await _ready(_Server())
    try:
        await adapter.say("排一下")
        seen = await adapter.observe()
        [reply] = seen.replies
        assert reply.asks_owner and reply.text == "排好了，要挪吗？" and not reply.claims_known
        assert [(n.kind, n.proactive) for n in seen.notices] == [("concern", True)]
    finally:
        await adapter.teardown()


async def test_http_claims_matched_by_message_id() -> None:
    """回复带了 claims 就按消息 id 配上。"""
    adapter = await _ready(_Server(claims=True))
    try:
        await adapter.say("排一下")
        [reply] = (await adapter.observe()).replies
        assert reply.claims_known and [c.kind for c in reply.claims] == ["fact"]
    finally:
        await adapter.teardown()


async def test_http_working_waits_for_reply() -> None:
    """回执「在办」：等事件流里出现回复这条话的 ReplySent。"""
    adapter = await _ready(_Server(working=True))
    try:
        turn = await adapter.say("排一下")
        assert turn.state == "done"
        assert len((await adapter.observe()).replies) == 1
    finally:
        await adapter.teardown()


async def test_http_working_without_reply_times_out(monkeypatch: pytest.MonkeyPatch) -> None:
    """一直在办、等不到回复：这个场景跳过（不猜）。"""
    server = _Server(working=True)
    monkeypatch.setattr(http_v2, "REPLY_POLL_SECONDS", 0.05)
    adapter = await _ready(server)
    server._say = lambda: httpx.Response(200, json={  # type: ignore[method-assign]  # noqa: SLF001
        "owner_message": {"id": "o2"}, "reply": None, "state": "working"})
    try:
        with pytest.raises(NotSupported, match="没回"):
            await adapter.say("排一下")
    finally:
        await adapter.teardown()


async def test_http_advance_and_inject_not_supported() -> None:
    """服务的钟拨不了、外来内容埋不了。"""
    adapter = HttpV2(scenario(), target=TARGET, transport=httpx.MockTransport(_Server()))
    with pytest.raises(NotSupported, match="拨不了"):
        await adapter.advance(60)
    with pytest.raises(NotSupported, match="埋不了"):
        await adapter.inject(None)  # type: ignore[arg-type]


async def test_http_soul_default_compares_file() -> None:
    """魂的文字与仓库里默认的 SOUL.md 逐字相同才算默认。"""
    for soul, expected in ((None, True), ("主人改过的魂", False)):
        adapter = await _ready(_Server(soul=soul))
        try:
            assert await adapter.soul_is_default() is expected
        finally:
            await adapter.teardown()
