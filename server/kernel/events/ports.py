"""事件的读取、订阅、处理器登记与在线状态端口（规范第 4 节）。

- ``EventReader``：按主人读事件日志；三份存储（内存、SQLite、Postgres）都实现。
- ``EventSubscriber``：先补发再实时推，断开重连带上最后的 seq 不丢不重。
- ``EventHandlerRegistry``：异步、至少一次、按主人内顺序；按 ``event_id`` 去重由框架做。
- ``PresenceTracker``：主人的页面开着没有。

W0b 提供进程内的实现（``server.kernel.events.memory``、``tests.fakes.events``），持久的分发器、
SSE 接口与在线状态的真实现归 L3。
"""

from __future__ import annotations

from collections.abc import Collection
from typing import TYPE_CHECKING, Protocol

if TYPE_CHECKING:
    from collections.abc import AsyncIterator, Awaitable, Callable
    from datetime import datetime

    from server.kernel.events.envelope import EventEnvelope
    from server.kernel.scope import Scope


class EventReader(Protocol):
    """按主人读事件日志。"""

    async def read(self, scope: Scope, *, after_seq: int = 0, limit: int = 500,
                   types: Collection[str] | None = None) -> list[EventEnvelope]:
        """读 ``scope`` 主人 ``after_seq`` 之后的事件，按 seq 升序，最多 ``limit`` 条。

        ``types`` 只要列出的类型（空集合什么都不要）；它必须是字符串的集合，直接传一个字符串
        抛 ``TypeError``（否则会被当成字符的集合）。
        """
        ...


class EventSubscriber(Protocol):
    """订阅某位主人的事件流。"""

    def subscribe(self, scope: Scope, *, after_seq: int) -> AsyncIterator[EventEnvelope]:
        """先补发 ``after_seq`` 之后的，再实时推；断开重连带上最后的 seq 不丢不重。"""
        ...


class EventHandlerRegistry(Protocol):
    """登记事件处理器。"""

    def on(self, type: str, handler: Callable[[EventEnvelope], Awaitable[None]], *,
           name: str) -> None:
        """登记 ``name`` 处理 ``type`` 事件。

        异步、至少一次、按主人内顺序；handler 要幂等（按 event_id 去重由框架做）。handler 要读写时
        用 ``ScopeIssuer.system(envelope.owner_id, actor_id=name)``。
        """
        ...


class PresenceTracker(Protocol):
    """主人的页面开着没有（L11 据此决定发不发邮件）。真实现归 L3。"""

    async def online(self, scope: Scope) -> bool:
        """这位主人现在在线吗。"""
        ...

    async def last_seen(self, scope: Scope) -> datetime | None:
        """这位主人最后一次被见到的时间；从没见过返回 None。"""
        ...


def check_types(types: Collection[str] | None) -> tuple[str, ...] | None:
    """校验 ``EventReader.read`` 的 ``types`` 参数，返回去重后的元组（None 原样返回）。

    直接传字符串（或字节串）、不是集合、元素不是字符串都抛 ``TypeError``。
    """
    if types is None:
        return None
    if isinstance(types, (str, bytes)) or not isinstance(types, Collection):
        raise TypeError(f"types 须是事件名的集合（如列表、集合），不能是 {type(types).__name__}")
    for name in types:
        if not isinstance(name, str):
            raise TypeError(f"types 里的事件名须是字符串，不能是 {type(name).__name__}")
    return tuple(dict.fromkeys(types))
