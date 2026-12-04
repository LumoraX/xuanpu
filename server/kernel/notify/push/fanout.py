"""一次推送尝试发给几台（N6 设计稿第 5.3 节「每次尝试」「收口」）。

投递记录里 ``targets: {订阅号: {state, accepted_at, received_at}}``：第一次尝试时把当时的订阅号都写成
``pending``；之后的重试只发给仍是 ``pending`` 的，后来新登记的设备不补发这一条。至多 10 台并发，每台
一次 ``POST``。

收口（``decide``）：

- 至少一台 ``ok`` → ``done``，回执 ``web_push:成功台数/总台数``（不含 endpoint）；
- 全部 ``gone`` → ``failed``、``no_subscription``；
- 没有 ``ok``、有 ``pending`` 且还能再试 → ``retry``（只重发这几台）；
- 没有 ``ok``、有 ``unknown`` → ``unknown``（结果不明时停下，不重发）；
- 其余 → ``failed``。
"""

from __future__ import annotations

import logging
from dataclasses import dataclass, field
from typing import TYPE_CHECKING, Any, Literal

import anyio

from server.kernel.events.clock import format_utc
from server.kernel.notify.push.payload import build_payload, delivery_tag
from server.kernel.notify.push.sender import (
    HIGH_URGENCY,
    SendResult,
    Target,
    encrypt,
    new_client,
    post,
    topic_for,
)

if TYPE_CHECKING:
    from collections.abc import Callable, Mapping, Sequence
    from datetime import datetime

    import httpx

    from server.kernel.notify.push.subscriptions import SubscriptionStore
    from server.kernel.notify.push.vapid import VapidKeys
    from server.kernel.scope import Scope
    from server.kernel.storage.ports import Document

logger = logging.getLogger(__name__)

type Outcome = Literal["done", "retry", "failed", "unknown"]

MAX_PARALLEL = 10
"""一次尝试至多同时发几台。"""
_STATE = {"ok": "ok", "gone": "gone", "expired": "gone", "pending": "pending",
          "unknown": "unknown", "failed": "failed"}
"""一台的发送结果 → 投递记录里这台的状态（403 也记 ``gone``，订阅另按 ``expired`` 删）。"""


@dataclass(frozen=True)
class Attempt:
    """一次尝试的结论。

    Attributes:
        outcome: ``done``、``retry``、``failed``、``unknown``。
        error_code: 失败时的短码；成功为 None。
        receipt: 成功时的回执（``web_push:k/n``）。
        targets: 改过的 ``targets``，由投递处理器与投递记录一起写。
        retry_after: 推送服务要求至少等的秒数（取各台最大的）；没给为 None。
    """

    outcome: Outcome
    error_code: str | None
    receipt: str | None
    targets: dict[str, dict[str, Any]] = field(default_factory=dict)
    retry_after: int | None = None


def new_target() -> dict[str, Any]:
    """投递记录里一台的初始样子。"""
    return {"state": "pending", "accepted_at": None, "received_at": None}


def decide(targets: Mapping[str, Mapping[str, Any]], results: Mapping[str, SendResult], *,
           can_retry: bool) -> Attempt:
    """按各台的状态收口（见模块说明）。"""
    states = [t["state"] for t in targets.values()]
    total = len(states)
    ok = states.count("ok")
    copy = {k: dict(v) for k, v in targets.items()}
    if ok:
        return Attempt("done", None, f"web_push:{ok}/{total}", copy)
    if not states or all(s == "gone" for s in states):
        return Attempt("failed", "no_subscription", None, copy)
    codes = [r.error for r in results.values() if r.error]
    code = codes[0] if codes else "push_failed"
    if "pending" in states and can_retry:
        waits = [r.retry_after for r in results.values() if r.retry_after is not None]
        return Attempt("retry", code, None, copy, max(waits) if waits else None)
    if "unknown" in states:
        return Attempt("unknown", code, None, copy)
    return Attempt("failed", code, None, copy)


class PushFanout:
    """一次尝试：选台、加密、并发发出、改订阅计数、交回结论。"""

    def __init__(self, *, subscriptions: SubscriptionStore, ttl: int,
                 now: Callable[[], datetime],
                 transport: httpx.AsyncBaseTransport | None = None) -> None:
        """注入订阅存储、``TTL``、时钟与（测试用的）HTTP 传输。"""
        self._subs = subscriptions
        self._ttl = ttl
        self._now = now
        self._transport = transport

    async def attempt(self, scope: Scope, keys: VapidKeys, delivery: Mapping[str, Any],
                      items: Sequence[Mapping[str, Any]], *, locale: str,
                      can_retry: bool) -> Attempt:
        """发给这次投递里还是 ``pending`` 的几台并收口。"""
        live = {d.id: d for d in await self._subs.list(scope)}
        raw = delivery.get("targets") or {sid: new_target() for sid in live}
        targets: dict[str, dict[str, Any]] = {k: dict(v) for k, v in raw.items()}
        sends: list[Document] = []
        for sid, target in targets.items():
            if target["state"] != "pending":
                continue
            if sid in live:
                sends.append(live[sid])
            else:
                target["state"] = "gone"  # 两次尝试之间主人删掉了，或已被清理
        results = await self._send_all(scope, keys, str(delivery["delivery_id"]), sends, items,
                                       locale)
        accepted = format_utc(self._now())
        for sid, result in results.items():
            targets[sid]["state"] = _STATE[result.state]
            if result.state == "ok":
                targets[sid]["accepted_at"] = accepted
            elif result.state == "failed":
                logger.error("推送服务拒收（%s），主机 %s", result.error,
                             live[sid].body["endpoint_host"])
        await self._subs.apply(scope, results)
        return decide(targets, results, can_retry=can_retry)

    async def _send_all(self, scope: Scope, keys: VapidKeys, delivery_id: str,
                        sends: Sequence[Document], items: Sequence[Mapping[str, Any]],
                        locale: str) -> dict[str, SendResult]:
        """至多 10 台并发，每台一次 ``POST``。"""
        results: dict[str, SendResult] = {}
        if not sends:
            return results
        urgent = any(str(i.get("kind", "")) in HIGH_URGENCY for i in items)
        urgency = "high" if urgent else "normal"
        topic = topic_for(delivery_tag(scope.owner_id, delivery_id, items))
        limiter = anyio.CapacityLimiter(MAX_PARALLEL)
        now = self._now()

        async def one(doc: Document) -> None:
            """发一台。"""
            async with limiter:
                body = doc.body
                target = Target(doc.id, body["endpoint"], body["p256dh"], body["auth"])
                plain = build_payload(owner_id=scope.owner_id, delivery_id=delivery_id,
                                      subscription_id=doc.id, items=items, locale=locale)
                results[doc.id] = await post(
                    client, target, encrypt(target, plain),
                    authorization=keys.authorization(target.endpoint, now), ttl=self._ttl,
                    urgency=urgency, topic=topic, now=now)

        async with new_client(self._transport) as client, anyio.create_task_group() as group:
            for doc in sends:
                group.start_soon(one, doc)
        return results


__all__ = ["MAX_PARALLEL", "Attempt", "PushFanout", "decide", "new_target"]
