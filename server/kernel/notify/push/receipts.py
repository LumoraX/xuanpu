"""到达回执与 A9 的量法（N6 设计稿第 5.9 节，契约稿第 13.1 节裁定 N6-2）。

Service Worker 收到 ``push``、显示系统通知之后回 ``POST /v2/push/receipts {d, s}``：只认本主人的投递号
与该投递里的订阅号，同一台重复回执只记第一次；时刻用服务端时钟（不信客户端时钟）。回执只写投递记录
的 ``targets[订阅号].received_at``，是度量记录，不经命令总线。

A9 拆成三段：排队（``posted_at`` → ``started_at``）、服务端（→ ``accepted_at``）、推送服务到浏览器
（→ ``received_at``）。``latency_report`` 只读投递记录、纯计算：``count`` 是（投递，设备）对数，
``within_60s`` 是 ``received_at − posted_at ≤ 60`` 秒的对数（没回执的算超时，分母不剔除），
``p50``、``p95`` 与 ``by_leg`` 只算有回执的。静默结束的合并批（没有 ``posted_at``）不计。
"""

from __future__ import annotations

import math
from typing import TYPE_CHECKING, Any

from server.kernel.errors import NotFoundError
from server.kernel.events.clock import format_utc, parse_utc
from server.kernel.storage.ports import VersionConflict

if TYPE_CHECKING:
    from collections.abc import Iterable, Mapping, Sequence
    from datetime import datetime

    from server.kernel.scope import Scope
    from server.kernel.storage.ports import Storage

DELIVERY = "notify.delivery"
"""投递记录的集合（同 ``notifier.DELIVERY``）。"""
CHANNEL = "web_push"
WITHIN = 60.0
"""A9 的门槛（秒）。"""
_ATTEMPTS = 5
_PAGE = 200


async def record_receipt(storage: Storage, scope: Scope, delivery_id: str,
                         subscription_id: str, now: datetime) -> bool:
    """记一台设备收到了；交回是不是第一次记。不是本主人的投递或订阅抛 ``NotFoundError``。"""
    for _ in range(_ATTEMPTS):
        doc = await storage.documents.get(scope, DELIVERY, delivery_id)
        targets = None if doc is None else doc.body.get("targets")
        if doc is None or doc.body.get("channel") != CHANNEL or not isinstance(targets, dict) \
                or subscription_id not in targets:
            raise NotFoundError("没有这次推送")
        if targets[subscription_id].get("received_at") is not None:
            return False
        stamped = {**targets, subscription_id: {**targets[subscription_id],
                                                "received_at": format_utc(now)}}
        try:
            async with storage.unit_of_work(scope) as uow:
                await uow.documents.put(scope, DELIVERY, delivery_id,
                                        {**doc.body, "targets": stamped}, label=doc.label,
                                        expected_version=doc.version)
        except VersionConflict:
            continue  # 投递处理器或另一台的回执同时改了这条：重读再记
        return True
    raise VersionConflict("回执争用过多，请稍后再试")


def _percentile(values: Sequence[float], q: float) -> float | None:
    """最近秩的百分位；没有值交回 None。"""
    if not values:
        return None
    ordered = sorted(values)
    rank = max(1, math.ceil(q * len(ordered)))
    return ordered[rank - 1]


def _gap(start: str | None, end: str | None) -> float | None:
    """两个时刻之差（秒）；缺一个交回 None。"""
    if start is None or end is None:
        return None
    return (parse_utc(end) - parse_utc(start)).total_seconds()


def _leg(values: Sequence[float]) -> dict[str, float | None]:
    """一段的 p50、p95。"""
    return {"p50": _percentile(values, 0.5), "p95": _percentile(values, 0.95)}


def latency_from(deliveries: Iterable[Mapping[str, Any]]) -> dict[str, Any]:
    """按投递记录算 A9（纯函数，见模块说明）。"""
    count = within = 0
    totals: list[float] = []
    legs: dict[str, list[float]] = {"queue": [], "server": [], "push_service": []}
    for body in deliveries:
        posted = body.get("posted_at")
        if posted is None:
            continue
        for target in (body.get("targets") or {}).values():
            count += 1
            total = _gap(posted, target.get("received_at"))
            if total is None:
                continue
            totals.append(total)
            within += total <= WITHIN
            for name, gap in (("queue", _gap(posted, body.get("started_at"))),
                              ("server", _gap(body.get("started_at"), target.get("accepted_at"))),
                              ("push_service", _gap(target.get("accepted_at"),
                                                    target.get("received_at")))):
                if gap is not None:
                    legs[name].append(gap)
    return {"count": count, "within_60s": within, **_leg(totals),
            "by_leg": {name: _leg(values) for name, values in legs.items()}}


async def latency_report(storage: Storage, scope: Scope, since: datetime) -> dict[str, Any]:
    """这位主人 ``since`` 以来发出的推送的 A9 报告（只读投递记录）。"""
    bodies: list[Mapping[str, Any]] = []
    after: str | None = None
    while True:
        page = await storage.documents.query(
            scope, DELIVERY, where={"channel": CHANNEL, "posted_at": {"$gte": format_utc(since)}},
            order_by="posted_at", limit=_PAGE, after=after)
        bodies.extend(d.body for d in page.items)
        if page.next_after is None:
            return latency_from(bodies)
        after = page.next_after


__all__ = ["WITHIN", "latency_from", "latency_report", "record_receipt"]
