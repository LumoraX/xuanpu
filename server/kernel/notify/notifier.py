"""``Notifier`` 的真实现（W0b 第 7.3 节、L11 设计稿第 5.2 节）：``OwnerNotifier``。

一条通知的路：判定是否主动 → 同类合并（只在带 ``ref`` 时）→ 月上限（主动的、``over_cap`` 时丢弃）→
按主人当地时间走判定表（``policy.route``）→ 一个事务写通知文档、当日计数（带期望版本）、
``notify.NotificationPosted`` 与要投递的记录 → 提交之后再排定时器（存储不许嵌套事务，定时器有
自己的事务）。提交后、排定时器前进程没了，投递记录停在 ``scheduled``，启动对账
（``DeliveryHandler.reconcile``）补排。

离开页面的投递只排定时器，真正发送由 ``delivery.DeliveryHandler`` 在 ``workflow.TimerFired`` 里做。

第二版推送（N6）生效时（构造时给了 ``push``）：渠道多一个 ``web_push``（钥匙就绪、主人没关、至少登记
了一台）；通知文档多一个 ``web_push`` 键；页面刚关的空档里（``StreamPresence`` 断开后 60 秒内仍算在线）
不再直接不发，而是 ``recheck_seconds`` 后再看一次，到点时投递处理器原有的「在线或已读 → 跳过」照常
过滤真开着页面的情形。没给 ``push`` 时与第一版逐字相同。
"""

from __future__ import annotations

import logging
from dataclasses import dataclass, field
from datetime import timedelta
from typing import TYPE_CHECKING, Any, Literal

from ulid import ULID

from server.kernel.events.clock import format_utc
from server.kernel.notify.events import NOTIFY_LABEL
from server.kernel.notify.policy import is_proactive, route
from server.kernel.notify.ports import NotifyOutcome
from server.kernel.notify.preferences import PreferenceStore
from server.kernel.notify.wallclock import local_now, next_local
from server.kernel.scope import OWNER_LABEL
from server.kernel.storage.ports import NotFound, VersionConflict

if TYPE_CHECKING:
    from collections.abc import Callable
    from datetime import datetime

    from server.kernel.connectors.sources import SourceDirectory
    from server.kernel.events.ports import PresenceTracker
    from server.kernel.models.ports import UsageBudget
    from server.kernel.notify.policy import Route
    from server.kernel.notify.ports import Notification, NotifySettings
    from server.kernel.notify.preferences import NotifyPreferences
    from server.kernel.notify.push.service import WebPush
    from server.kernel.owner.ports import OwnerProfile, OwnerProfiles
    from server.kernel.scope import Scope
    from server.kernel.storage.ports import Storage, UnitOfWork
    from server.kernel.workflow.ports import Scheduler

logger = logging.getLogger(__name__)

type Channel = Literal["email", "self_message", "web_push"]
"""离开页面的渠道名。"""

DELIVER_TOPIC = "notify.deliver"
"""投递定时器的 topic。"""
NOTIFICATION = "notify.notification"
"""通知文档的集合。"""
DAYCOUNT = "notify.daycount"
"""当日计数文档的集合（id 是主人当地日期）。"""
DELIVERY = "notify.delivery"
"""投递记录的集合。"""
CHANNELS: tuple[Channel, ...] = ("email", "self_message")
"""第一版离开页面的渠道。"""
PUSH_CHANNEL: Channel = "web_push"
"""第二版推送生效时多出的渠道（N6）。"""
_ATTEMPTS = 5
"""事务冲突时整条重来的最多次数。"""


def timer_key(delivery_id: str) -> str:
    """投递定时器的 key。"""
    return f"notify.deliver:{delivery_id}"


def batch_id(local_end: datetime, channel: str) -> str:
    """静默结束时合并投递的投递号：当地静默结束的日期与时刻 + 渠道。

    带上时刻：主人当天把静默结束改晚，新攒的通知进新的批次，不会落进已经收口的那一批而永远不发。
    """
    return f"quiet-{local_end:%Y%m%d%H%M}:{channel}"


def new_notification_id() -> str:
    """新的通知号。"""
    return f"ntf_{ULID()}"


@dataclass
class _Plan:
    """一条要落库的通知：文档、计数与提交后要排的定时器。"""

    notification_id: str
    body: dict[str, Any]
    route: Route
    day: str
    deliveries: list[tuple[str, Channel, datetime]] = field(default_factory=list)
    timers: list[tuple[str, datetime, bool]] = field(default_factory=list)
    rechecks: set[str] = field(default_factory=set)


class OwnerNotifier:
    """满足 ``Notifier``：按主人的设置、时区、在线与月上限决定一条通知怎么走。"""

    def __init__(self, *, storage: Storage, profiles: OwnerProfiles, budget: UsageBudget,
                 presence: PresenceTracker, scheduler: Scheduler,
                 sources: SourceDirectory | None, email_configured: bool,
                 now: Callable[[], datetime], push: WebPush | None = None) -> None:
        """注入端口、是否配了发信（SMTP）与时钟（带时区；评测用假时钟）；推送生效时给 ``push``。"""
        self._storage = storage
        self._profiles = profiles
        self._budget = budget
        self._presence = presence
        self._scheduler = scheduler
        self._sources = sources
        self._email_configured = email_configured
        self._now = now
        self._push = push
        self.preferences = PreferenceStore(storage)

    async def settings(self, scope: Scope) -> NotifySettings:
        """主人的通知设置（端口形状）。"""
        return (await self.preferences.get(scope)).to_settings()

    async def remaining_today(self, scope: Scope) -> int:
        """今天（主人当地）还剩几个主动名额。"""
        prefs = await self.preferences.get(scope)
        profile = await self._profiles.profile(scope)
        day = local_now(self._now(), profile.timezone).date().isoformat()
        doc = await self._storage.documents.get(scope, DAYCOUNT, day)
        used = 0 if doc is None else int(doc.body["count"])
        return max(0, prefs.daily_limit - used)

    async def email_available(self, scope: Scope) -> bool:
        """配了发信、且主人有邮箱。"""
        if not self._email_configured:
            return False
        return bool((await self._profiles.profile(scope)).email)

    async def self_message_available(self, scope: Scope) -> bool:
        """主人连了「发给自己」的来源（飞书）。"""
        if self._sources is None:
            return False
        return bool(await self._sources.sources(scope, "self_message"))

    async def notify(self, scope: Scope, notification: Notification) -> NotifyOutcome:
        """发一条：合并、月上限、判定表、落库、排投递；事务冲突整条重来。"""
        proactive = is_proactive(notification)
        for _ in range(_ATTEMPTS):
            try:
                return await self._notify_once(scope, notification, proactive)
            except (VersionConflict, NotFound):
                continue
        raise VersionConflict("通知计数争用过多，请稍后再试")

    async def _notify_once(self, scope: Scope, n: Notification,
                           proactive: bool) -> NotifyOutcome:
        """一次尝试；冲突时抛 ``VersionConflict`` 由外层重来。"""
        merged = await self._merge(scope, n)
        if merged is not None:
            return merged
        if proactive and await self._budget.state(scope) == "over_cap":
            # 月上限已到：主动的（含晨报）不送，什么都不存
            return NotifyOutcome("dropped", new_notification_id(), "budget")
        prefs = await self.preferences.get(scope)
        profile = await self._profiles.profile(scope)
        now = self._now()
        local = local_now(now, profile.timezone)
        day = local.date().isoformat()
        count_doc = await self._storage.documents.get(scope, DAYCOUNT, day)
        used = 0 if count_doc is None else int(count_doc.body["count"])
        decided = route(n, proactive=proactive, settings=prefs.to_settings(),
                        local=local.time(), used_today=used)
        plan = self._plan(n, proactive, decided, now, day)
        await self._plan_channels(scope, plan, prefs, profile, now)
        async with self._storage.unit_of_work(scope) as uow:
            await self._write(scope, uow, plan, now,
                              None if count_doc is None else count_doc.version, used)
        await self._schedule(scope, plan)
        return NotifyOutcome(decided.status, plan.notification_id, decided.reason)

    def _plan(self, n: Notification, proactive: bool, decided: Route, now: datetime,
              day: str) -> _Plan:
        """通知文档的初稿；渠道状态先都是 ``none``。"""
        nid = new_notification_id()
        body: dict[str, Any] = {
            "notification_id": nid, "kind": n.kind, "urgency": n.urgency, "title": n.title,
            "body": n.body, "ref": n.ref, "proactive": proactive, "state": decided.status,
            "reason": decided.reason, "read": False, "merged_count": 1, "at": format_utc(now),
            "email": "none", "self_message": "none", "quiet_until": None}
        if self._push is not None:
            body[PUSH_CHANNEL] = "none"
        if not n.merge:
            body["merge"] = False  # 推送据此让系统通知顶替旧的那条时再响一次
        return _Plan(nid, body, decided, day)

    async def _plan_channels(self, scope: Scope, plan: _Plan, prefs: NotifyPreferences,
                             profile: OwnerProfile, now: datetime) -> None:
        """按判定的 ``offpage`` 与主人在不在线，定各渠道的状态与要排的定时器。"""
        offpage = plan.route.offpage
        if offpage == "none":
            return
        channels = await self._channels(scope, prefs, profile)
        if not channels:
            return
        if offpage == "now":
            at = now
            recheck = False
            if await self._presence.online(scope):
                if self._push is None:
                    return  # 页面开着：只亮通知块，不发
                # 第二版推送生效：页面可能刚关（宽限 60 秒内仍算在线），过一会儿再看一次
                at = now + timedelta(seconds=self._push.recheck_seconds)
                recheck = True
            for channel in channels:
                delivery_id = f"{plan.notification_id}:{channel}"
                plan.body[channel] = "scheduled"
                plan.deliveries.append((delivery_id, channel, at))
                if recheck:
                    plan.rechecks.add(delivery_id)
                plan.timers.append((delivery_id, at, False))
            return
        # 静默结束再发：同一夜的共用一个合并投递，到点时再看在不在线、读没读
        quiet_end = next_local(now, profile.timezone, prefs.to_settings().quiet_end)
        local_end = local_now(quiet_end, profile.timezone)
        plan.body["quiet_until"] = format_utc(quiet_end)
        for channel in channels:
            plan.body[channel] = "quiet"
            plan.timers.append((batch_id(local_end, channel), quiet_end, True))

    async def _channels(self, scope: Scope, prefs: NotifyPreferences,
                        profile: OwnerProfile) -> list[Channel]:
        """这位主人现在能用的离开页面的渠道。"""
        out: list[Channel] = []
        if prefs.email_enabled and self._email_configured and profile.email:
            out.append("email")
        if prefs.self_message_enabled and await self.self_message_available(scope):
            out.append("self_message")
        if (self._push is not None and prefs.push_enabled and self._push.available()
                and await self._push.devices(scope)):
            out.append(PUSH_CHANNEL)
        return out

    async def _write(self, scope: Scope, uow: UnitOfWork, plan: _Plan, now: datetime,
                     count_version: int | None, used: int) -> None:
        """一个事务：通知、计数（带期望版本）、投递记录与 ``NotificationPosted``。"""
        await uow.documents.put(scope, NOTIFICATION, plan.notification_id, plan.body,
                                label=NOTIFY_LABEL, expected_version=None)
        if plan.route.counts:
            await uow.documents.put(scope, DAYCOUNT, plan.day,
                                    {"date": plan.day, "count": used + 1},
                                    label=OWNER_LABEL, expected_version=count_version)
        for delivery_id, channel, at in plan.deliveries:
            record = new_delivery(delivery_id, channel, [plan.notification_id], at)
            if channel == PUSH_CHANNEL:
                record["posted_at"] = format_utc(now)  # 量 A9 的起点（N6 设计稿第 5.9 节）
            if delivery_id in plan.rechecks:
                record["recheck"] = True  # 到点仍在宽限里时投递处理器再排一次
            await uow.documents.put(scope, DELIVERY, delivery_id, record,
                                    label=NOTIFY_LABEL, expected_version=None)
        body = plan.body
        uow.events.append("notify.NotificationPosted", {
            "notification_id": plan.notification_id, "kind": body["kind"],
            "urgency": body["urgency"], "title": body["title"], "ref": body["ref"],
            "proactive": body["proactive"], "outcome": body["state"], "at": now},
            label=NOTIFY_LABEL)

    async def _schedule(self, scope: Scope, plan: _Plan) -> None:
        """提交之后排定时器；排失败记 ERROR，投递记录 / 通知上的渠道状态留着，启动对账补排。"""
        for delivery_id, at, batch in plan.timers:
            payload: dict[str, Any] = {"delivery_id": delivery_id}
            if batch:
                payload["batch"] = True
            try:
                await self._scheduler.schedule(scope, key=timer_key(delivery_id), at=at,
                                               topic=DELIVER_TOPIC, payload=payload)
            except Exception:
                logger.exception("投递定时器没排上，留待启动对账补排：%s", delivery_id)

    async def _merge(self, scope: Scope, n: Notification) -> NotifyOutcome | None:
        """同一 ``(kind, ref)`` 还有未读的就并进去；不带 ``ref`` 的不合并。

        ``merge=False``（第二版，契约稿第 9.4 节；N3 的到点前提醒）不并：另起一条通知，照
        ``route()`` 计数、选渠道、排投递，推送与邮件都照常发，免得主人没读第一条时提醒被吞掉。
        """
        if not n.ref or not n.merge:
            return None
        page = await self._storage.documents.query(
            scope, NOTIFICATION, where={"kind": n.kind, "ref": n.ref, "read": False},
            order_by="-at", limit=1)
        if not page.items:
            return None
        doc = page.items[0]
        now = self._now()
        count = int(doc.body["merged_count"]) + 1
        body = {**doc.body, "merged_count": count, "title": n.title, "body": n.body,
                "at": format_utc(now)}
        async with self._storage.unit_of_work(scope) as uow:
            await uow.documents.put(scope, NOTIFICATION, doc.id, body, label=doc.label,
                                    expected_version=doc.version)
            uow.events.append("notify.NotificationMerged", {
                "notification_id": doc.id, "merged_count": count, "at": now}, label=doc.label)
        return NotifyOutcome("dropped", doc.id, "merged")


def new_delivery(delivery_id: str, channel: Channel, notification_ids: list[str],
                 at: datetime) -> dict[str, Any]:
    """一条新的投递记录（``scheduled``）。"""
    return {"delivery_id": delivery_id, "channel": channel,
            "notification_ids": list(notification_ids), "state": "scheduled", "attempts": 0,
            "at": format_utc(at), "decision_id": None, "error_code": None}


__all__ = ["CHANNELS", "DAYCOUNT", "PUSH_CHANNEL", "DELIVERY", "DELIVER_TOPIC", "NOTIFICATION", "Channel",
           "OwnerNotifier", "batch_id", "new_delivery", "new_notification_id", "timer_key"]
