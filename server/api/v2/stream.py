"""``GET /v2/stream``：主人自己的事件流（SSE），断点续传、逐轮重认证（L3 规范第 8 节）。

- 起点是 ``max(after_seq, Last-Event-ID)``；两者都必须是 ``0..2**63-1`` 的整数，否则 400；
- 每条事件一帧：``id`` 是 ``seq``，``event`` 是事件类型，``data`` 是信封加 ``stage``；
- 空闲时每 ``keepalive`` 秒发一行注释；距上次认证成功超过 ``keepalive`` 秒就重新认证——空闲轮
  发完注释之后、忙时在推下一条事件之前——认证失败或主人变了就结束（忙的流同样会被撤销）；
- 开流时登记在线，``finally`` 里无论客户端断开还是被取消都登记离开并关掉订阅；登记用的时间来自
  注入的时钟（默认 ``server.kernel.events.clock.utc_now``）。
"""

from __future__ import annotations

import asyncio
from typing import TYPE_CHECKING, Annotated, Any, Protocol, cast

import anyio
from fastapi import APIRouter, Depends, Request
from starlette.responses import StreamingResponse

from server.api.sse import KEEPALIVE_SECONDS, frame
from server.api.v2.deps import require_scope
from server.contexts.experience.stage.mapping import stage_event
from server.kernel.errors import AuthenticationError, InvalidRequestError
from server.kernel.events.clock import utc_now
from server.kernel.events.ports import EventSubscriber, PresenceTracker
from server.kernel.owner.ports import OwnerProfiles
from server.kernel.scope import Scope

if TYPE_CHECKING:
    from collections.abc import AsyncIterator, Callable
    from datetime import datetime

    from server.composition import Composer
    from server.kernel.events.envelope import EventEnvelope

__all__ = ["cursor_param", "envelope_json", "event_frames", "router"]

MAX_SEQ = 2**63 - 1
"""游标上限：数据库里的 bigint 上界。"""



class PresenceStream(PresenceTracker, Protocol):
    """在线登记的写侧：``PresenceTracker`` 端口只读，真实现与假件另有 connect / disconnect。"""

    def connect(self, owner_id: str, at: datetime) -> None:
        """主人打开了一条流。"""
        ...

    def disconnect(self, owner_id: str, at: datetime) -> None:
        """主人关掉了一条流。"""
        ...


ScopeDep = Annotated[Scope, Depends(require_scope)]


def cursor_param(raw: str | None, name: str) -> int:
    """把游标字符串解析成 ``0..MAX_SEQ`` 的整数；没给是 0；不合法抛 ``InvalidRequestError``（400）。"""
    if raw is None or raw == "":
        return 0
    text = raw.strip()
    if not text.isascii() or not text.isdigit():
        raise InvalidRequestError(f"{name} 必须是非负整数")
    value = int(text)
    if value > MAX_SEQ:
        raise InvalidRequestError(f"{name} 太大")
    return value


def envelope_json(envelope: EventEnvelope, *, locale: str) -> dict[str, Any]:
    """一条事件的对外表示：信封字段加 ``trust`` 与 ``stage``（映射不上为 None）。"""
    return {
        "event_id": envelope.event_id,
        "seq": envelope.seq,
        "type": envelope.type,
        "actor": {"kind": envelope.actor.kind, "id": envelope.actor.id},
        "at": envelope.at.isoformat(),
        "commission_id": envelope.commission_id,
        "causation_id": envelope.causation_id,
        "payload": envelope.payload,
        "trust": envelope.label.trust,
        "stage": stage_event(envelope, locale=locale),
    }


async def _still_same_owner(request: Request, scope: Scope) -> bool:
    """重新认证：认不出或换了主人就是 False。"""
    try:
        current = await require_scope(request)
    except AuthenticationError:
        return False
    return current.owner_id == scope.owner_id


async def event_frames(request: Request, scope: Scope, *, subscriber: EventSubscriber,
                       presence: PresenceStream, after_seq: int, locale: str,
                       keepalive: float = KEEPALIVE_SECONDS,
                       now: Callable[[], datetime] = utc_now) -> AsyncIterator[bytes]:
    """逐帧产出事件；空闲时发保活，认证超过 ``keepalive`` 秒就重认证（忙时也一样），
    客户端断开或认证失效就结束。``now`` 是在线登记用的时钟。"""
    owner = str(scope.owner_id)
    presence.connect(owner, now())
    source = subscriber.subscribe(scope, after_seq=after_seq).__aiter__()
    pending: asyncio.Future[EventEnvelope] | None = None
    loop = asyncio.get_running_loop()
    authed_at = loop.time()
    try:
        while not await request.is_disconnected():
            if pending is None:
                pending = asyncio.ensure_future(anext(source))
            done, _ = await asyncio.wait({pending}, timeout=keepalive)
            if not done:
                # 保活轮：发注释后重认证，失效就收口（pending 留给 finally 取消）
                yield b": keepalive\n\n"
                if not await _still_same_owner(request, scope):
                    return
                authed_at = loop.time()
                continue
            try:
                envelope = pending.result()
            except StopAsyncIteration:
                return
            finally:
                pending = None
            if loop.time() - authed_at >= keepalive:
                # 忙的流：推下一条之前，认证已过期就先重认证，撤销了这条也不推
                if not await _still_same_owner(request, scope):
                    return
                authed_at = loop.time()
            yield frame(envelope.type, envelope_json(envelope, locale=locale),
                        event_id=str(envelope.seq))
    finally:
        # 取消也要收尾：屏蔽取消，先取消补读、关订阅，再无论如何登记离开
        try:
            with anyio.CancelScope(shield=True):
                if pending is not None:
                    pending.cancel()
                    await asyncio.gather(pending, return_exceptions=True)
                closer = getattr(source, "aclose", None)
                if closer is not None:
                    await closer()
        finally:
            presence.disconnect(owner, now())


def router(composer: Composer) -> APIRouter:
    """事件流接口。"""
    api = APIRouter()

    @api.get("/stream")
    async def stream(request: Request, scope: ScopeDep, after_seq: str | None = None) -> StreamingResponse:
        """主人自己的事件流；游标不合法 400。"""
        start = max(cursor_param(after_seq, "after_seq"),
                    cursor_param(request.headers.get("Last-Event-ID"), "Last-Event-ID"))
        profiles = cast("OwnerProfiles", composer.port(OwnerProfiles))
        locale = (await profiles.profile(scope)).locale
        frames = event_frames(
            request, scope, subscriber=cast("EventSubscriber", composer.port(EventSubscriber)),
            presence=cast("PresenceStream", composer.port(PresenceTracker)),
            after_seq=start, locale=locale, now=utc_now)
        return StreamingResponse(frames, media_type="text/event-stream", headers={
            "Cache-Control": "no-cache", "X-Accel-Buffering": "no"})

    return api
