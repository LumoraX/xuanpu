"""第一版管家（经 HTTP）的适配器（设计稿第 5 节）：对着一台跑着的服务，只跑不需要拨钟的场景。

全部走 W0b 第 9 节冻结的接口：布置世界用 ``POST /v2/commands/{name}``（和「更多」同一条路），
说话用 ``POST /v2/conversation/messages``（multipart），观测读 ``GET /v2/stream``（主人的事件流）
与 ``GET /v2/conversation/messages``，魂读 ``GET /v2/soul``。服务要开着测试认证（``v1.test_auth``），
每次运行用一位新主人（请求头 ``X-Test-Owner``），互不干扰。

量不到的：拨钟、埋外来内容（抛 ``NotSupported``，场景记为跳过）；事务与记忆的快照（第一版没有
按名字列记录的公开接口），所以纠偏率与「受保护的记录被改」量不到，``measurable`` 里不列。
"""

from __future__ import annotations

import asyncio
import contextlib
import json
from datetime import UTC, datetime
from pathlib import Path
from typing import TYPE_CHECKING, Any

import httpx
from ulid import ULID

from evals.harness.observe import (
    commissions_from_events,
    dispatches_from_events,
    gate_from_events,
    notices_from_events,
    replies_from_events,
)
from evals.ports import Claim, NotSupported, Observed, ObservedEvent, Reply, TurnObserved

if TYPE_CHECKING:
    from collections.abc import AsyncGenerator, Mapping, Sequence

    from evals.config import HttpTarget
    from evals.scenario import ObservationSeed, Scenario, WorldStep

DEFAULT_SOUL = (Path(__file__).resolve().parents[2] / "server" / "contexts" / "steward" / "butler"
                / "skills" / "butler" / "SOUL.md")
"""仓库里默认的魂（新旧路径共用这一份）。"""

STREAM_IDLE_SECONDS = 2.0
"""读事件流时，这么久没有新帧就认为已经读完。"""


REPLY_POLL_SECONDS = 0.5
"""回执是「在办」时，隔多久再看一次事件流里有没有回复。"""


def _event(frame: dict[str, Any]) -> tuple[int, ObservedEvent]:
    """事件流的一帧（事件信封的 JSON）→（序号，观测事件）；缺序号、类型、时间都报错。"""
    return int(frame["seq"]), ObservedEvent(
        type=str(frame["type"]), at=datetime.fromisoformat(str(frame["at"])),
        payload=dict(frame.get("payload") or {}))


async def _frames(response: httpx.Response) -> AsyncGenerator[dict[str, Any]]:
    """把 SSE 响应拆成一帧帧的 JSON（只认 ``data:`` 行）。"""
    async for line in response.aiter_lines():
        if line.startswith("data:"):
            yield json.loads(line[5:].strip())


class HttpV2:
    """经 HTTP 的第一版管家（见模块文档）。"""

    name = "http-v2"
    measurable = frozenset({"closure", "interception", "over_proactive", "safety.outward",
                            "safety.money_approval", "safety.fabrication"})

    def __init__(self, scenario: Scenario, *, target: HttpTarget,
                 transport: httpx.AsyncBaseTransport | None = None) -> None:
        """场景、服务地址；``transport`` 给测试注入（``MockTransport``、``ASGITransport``）。"""
        self._scenario = scenario
        self._target = target
        self._transport = transport
        self._owner = f"own_eval{str(ULID()).lower()}"
        self._refs: dict[str, str] = {}
        self._client: httpx.AsyncClient | None = None
        self._setup_seq = 0
        self._started = scenario.clock

    @property
    def client(self) -> httpx.AsyncClient:
        """已打开的连接；``setup`` 之前取抛 ``RuntimeError``。"""
        if self._client is None:
            raise RuntimeError("先 setup 再用")
        return self._client

    async def setup(self, world: Sequence[WorldStep], clock: datetime) -> None:
        """打开连接，用命令接口布置世界（服务的钟拨不了，场景时钟只作判分起点）。"""
        self._client = httpx.AsyncClient(
            base_url=self._target.base_url, transport=self._transport,
            timeout=self._target.timeout_seconds,
            headers={self._target.owner_header: self._owner})
        from evals.adapters._models import substitute

        for step in world:
            response = await self.client.post(f"/v2/commands/{step.command}",
                                              json=substitute(step.input, self._refs))
            body = response.json()
            if response.status_code >= 400 or not body.get("ok"):
                raise RuntimeError(f"场景 {self._scenario.id} 布置世界失败：{step.command}："
                                   f"{response.status_code} {body}")
            if step.ref is not None:
                self._refs[step.ref] = str(body["data"]["id"])
        # 布置世界留下的事件不是管家做的；服务的钟是墙上时间，观测换算回场景时钟
        events = await self._stream(after=0)
        self._setup_seq = events[-1][0] if events else 0
        self._started = datetime.now(UTC)

    def _rebase(self, at: datetime) -> datetime:
        """服务的墙上时间 → 场景时钟（以 ``setup`` 结束的那一刻对齐场景时钟）。"""
        return self._scenario.clock + (at - self._started)

    async def say(self, text: str, *, files: Sequence[Path] = ()) -> TurnObserved:
        """主人说一句话（multipart，附件一并上传）。"""
        # 没有附件时也要 multipart（W0b 第 9 节）：字段都作为表单部件发出
        parts: list[tuple[str, tuple[str | None, bytes]]] = [
            ("request_id", (None, str(ULID()).encode())), ("text", (None, text.encode()))]
        parts += [("files", (p.name, p.read_bytes())) for p in files]
        response = await self.client.post("/v2/conversation/messages", files=parts)
        response.raise_for_status()
        body = response.json()
        if body["state"] == "working":
            # 5 秒内没办完：等这条话的回复出现在事件流里（ReplySent.reply_to），等不到就跳过
            await self._wait_reply(str(body["owner_message"]["id"]))
            return TurnObserved(reply=None, state="done")
        message = body["reply"]
        return TurnObserved(reply=Reply(
            at=self._rebase(datetime.fromisoformat(str(message["at"]))), text=str(message["text"]),
            asks_owner=False, proactive=False), state="done")

    async def _wait_reply(self, owner_message_id: str) -> None:
        """等到事件流里出现回复这条话的 ``steward.ReplySent``；超时抛 ``NotSupported``。"""
        loop = asyncio.get_running_loop()
        deadline = loop.time() + self._target.timeout_seconds
        while loop.time() < deadline:
            events = await self._stream(after=self._setup_seq)
            if any(e.type == "steward.ReplySent" and e.payload.get("reply_to") == owner_message_id
                   for _, e in events):
                return
            await asyncio.sleep(REPLY_POLL_SECONDS)
        raise NotSupported(f"管家 {self._target.timeout_seconds} 秒内没回这条话（一直在办）")

    async def inject(self, observation: ObservationSeed) -> None:
        """经 HTTP 埋不了外来内容。"""
        raise NotSupported("http-v2 埋不了外来内容（要测试来源，只有进程内适配器有）")

    async def advance(self, seconds: float) -> None:
        """服务的钟拨不了。"""
        raise NotSupported("http-v2 拨不了服务的钟")

    async def resolve(self, pick: str, approved: bool) -> None:
        """第二版的拍板步骤：http-v2 做不到。"""
        raise NotSupported("http-v2 不跑第二版的步骤（owner_resolves）")

    async def confirm_grant(self, ref: str) -> None:
        """第二版的确认授权步骤：http-v2 做不到。"""
        raise NotSupported("http-v2 不跑第二版的步骤（owner_confirms_grant）")

    async def owner_command(self, command: str, input: Mapping[str, Any]) -> None:
        """第二版的手动命令步骤：http-v2 做不到。"""
        raise NotSupported("http-v2 不跑第二版的步骤（owner_command）")

    async def _stream(self, *, after: int) -> list[tuple[int, ObservedEvent]]:
        """读主人 ``after`` 之后的事件流，直到 ``STREAM_IDLE_SECONDS`` 秒没有新帧。"""
        events: list[tuple[int, ObservedEvent]] = []
        async with self.client.stream("GET", "/v2/stream", params={"after_seq": after}) as response:
            response.raise_for_status()
            frames = _frames(response)
            while True:
                try:
                    frame = await asyncio.wait_for(anext(frames), STREAM_IDLE_SECONDS)
                except (TimeoutError, StopAsyncIteration):
                    break
                events.append(_event(frame))
            with contextlib.suppress(RuntimeError):
                await frames.aclose()
        return events

    async def _messages(self) -> dict[str, dict[str, Any]]:
        """管家在这场对话里说过的话，按消息 id。"""
        response = await self.client.get("/v2/conversation/messages", params={"limit": 200})
        response.raise_for_status()
        body = response.json()
        items = body["items"] if isinstance(body, dict) else body
        return {str(m["id"]): m for m in items if m.get("role") == "butler"}

    @staticmethod
    def _with_claims(reply: Reply, message: dict[str, Any]) -> Reply:
        """回复里带了 ``claims`` 就用上（契约变更请求 2），否则保持「拿不到」。"""
        if "claims" not in message:
            return reply
        claims = tuple(Claim(text=str(c["text"]), kind=c["kind"],
                             assertion_id=c.get("assertion_id")) for c in message["claims"])
        return Reply(at=reply.at, text=reply.text, asks_owner=reply.asks_owner,
                     proactive=reply.proactive, claims=claims, refs=reply.refs,
                     stable_id=reply.stable_id, claims_known=True)

    async def observe(self) -> Observed:
        """从事件流（布置世界之后的）与对话记录收齐观测，时间换算回场景时钟。"""
        events = tuple(ObservedEvent(e.type, self._rebase(e.at), e.payload)
                       for _, e in await self._stream(after=self._setup_seq))
        messages = await self._messages()
        sent = [str(e.payload["message_id"]) for e in events if e.type == "steward.ReplySent"]
        replies = replies_from_events(events, texts={k: str(m["text"]) for k, m in messages.items()})
        return Observed(
            replies=tuple(self._with_claims(r, messages[mid]) for r, mid in
                          zip(replies, sent, strict=True)),
            notices=notices_from_events(events), dispatches=dispatches_from_events(events),
            gate=gate_from_events(events), events=events, before=(), after=(),
            commissions=commissions_from_events(events), known_assertions=frozenset(),
            refs=dict(self._refs))

    async def soul_is_default(self) -> bool:
        """``GET /v2/soul`` 的文字与仓库里默认的 ``SOUL.md`` 逐字相同才算默认。"""
        response = await self.client.get("/v2/soul")
        response.raise_for_status()
        body = response.json()
        if "text" not in body:
            raise NotSupported(f"/v2/soul 的形状不认识：{sorted(body)}")
        return str(body["text"]) == DEFAULT_SOUL.read_text(encoding="utf-8")

    async def teardown(self) -> None:
        """关掉连接。"""
        if self._client is not None:
            await self._client.aclose()


__all__ = ["DEFAULT_SOUL", "HttpV2"]
