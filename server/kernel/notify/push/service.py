"""``WebPush``：推送渠道的收口（N6 设计稿第 5 节），组合模块交出、通知线与 HTTP 共用。

- 就绪时 ``ensure_keys`` 按「配置 → 保管库 → 生成并存入」取 VAPID 密钥；取到之前 ``available()`` 为假；
- ``ready(scope, delivery)``：这次投递能不能推（没钥匙、没订阅、一小时超了上限各给一个短码）；
- ``attempt``：一次尝试，见 ``fanout``；
- 订阅的登记、列出、删除在 ``subscriptions``，回执与度量在 ``receipts``。
"""

from __future__ import annotations

import logging
from datetime import timedelta
from typing import TYPE_CHECKING, Any

from server.kernel.events.clock import format_utc
from server.kernel.notify.push.fanout import PushFanout, new_target
from server.kernel.notify.push.subscriptions import SubscriptionStore, resolve_host
from server.kernel.notify.push.vapid import load_keys

if TYPE_CHECKING:
    from collections.abc import Callable, Mapping, Sequence
    from datetime import datetime

    import httpx

    from server.kernel.config_sections.v2_push import PushSection
    from server.kernel.notify.push.fanout import Attempt
    from server.kernel.notify.push.subscriptions import Resolver
    from server.kernel.notify.push.vapid import VapidKeys
    from server.kernel.owner.ports import OwnerProfiles
    from server.kernel.scope import Scope
    from server.kernel.secrets import SecretVault
    from server.kernel.storage.ports import Storage

logger = logging.getLogger(__name__)

CHANNEL = "web_push"
"""渠道名。"""
DELIVERY = "notify.delivery"
"""投递记录的集合（同 ``notifier.DELIVERY``；这里不 import 通知线，免得循环）。"""
RATE_WINDOW = timedelta(hours=1)
"""每位主人推送上限的时间窗。"""


class WebPush:
    """推送渠道：钥匙、订阅、一次尝试与就绪检查。"""

    def __init__(self, *, storage: Storage, section: PushSection, subject: str,
                 profiles: OwnerProfiles, now: Callable[[], datetime],
                 transport: httpx.AsyncBaseTransport | None = None,
                 resolve: Resolver = resolve_host) -> None:
        """注入存储、配置段、联系地址、主人资料、时钟；测试另可注入 HTTP 传输与解析器。"""
        self._storage = storage
        self.section = section
        self._subject = subject
        self._profiles = profiles
        self._now = now
        self._keys: VapidKeys | None = None
        self.subscriptions = SubscriptionStore(
            storage, hosts=section.endpoint_hosts, max_devices=section.max_devices, now=now,
            resolve=resolve)
        self._fanout = PushFanout(subscriptions=self.subscriptions, ttl=section.ttl_seconds,
                                  now=now, transport=transport)

    async def ensure_keys(self, vault: SecretVault) -> VapidKeys:
        """取（或生成）VAPID 密钥；配置自相矛盾抛 ``VapidConfigError``。"""
        if self._keys is None:
            self._keys = await load_keys(self.section, vault, self._subject)
        return self._keys

    def now(self) -> datetime:
        """组合根的时钟（回执用服务端时刻）。"""
        return self._now()

    def available(self) -> bool:
        """钥匙就绪没有（段开着、有联系地址才会造出本对象）。"""
        return self._keys is not None

    @property
    def public_key(self) -> str | None:
        """浏览器订阅要的 ``applicationServerKey``；没就绪为 None。"""
        return None if self._keys is None else self._keys.public_key

    @property
    def recheck_seconds(self) -> int:
        """页面刚关时过多久再看一次。"""
        return self.section.recheck_seconds

    async def devices(self, scope: Scope) -> int:
        """这位主人登记了几台。"""
        return await self.subscriptions.count(scope)

    async def initial_targets(self, scope: Scope) -> dict[str, dict[str, Any]]:
        """第一次尝试时这次投递要发的几台：此刻登记着的订阅，都是 ``pending``。"""
        return {doc.id: new_target() for doc in await self.subscriptions.list(scope)}

    async def ready(self, scope: Scope, delivery: Mapping[str, Any]) -> str | None:
        """这次投递现在能不能推：能推交回 None，不能交回短码。

        先清理长期失败的订阅；第一次尝试时再核每小时上限（超了记 WARNING）。
        """
        if self._keys is None:
            return "not_configured"
        await self.subscriptions.prune_stale(scope)
        if not await self.subscriptions.count(scope):
            return "no_subscription"
        if delivery.get("started_at") is None and await self._over_rate(scope):
            logger.warning("这位主人一小时内的推送超过 %d 条，这一条不推", self.section.max_per_hour)
            return "rate_limited"
        return None

    async def _over_rate(self, scope: Scope) -> bool:
        """一小时内开始发的推送投递已满 ``max_per_hour`` 条。

        是软上限：核对与记 ``started_at`` 不在一个事务里，同时到点的几条可能一起越过；它防的是通知线
        的错误刷屏，不是精确计费。
        """
        since = format_utc(self._now() - RATE_WINDOW)
        page = await self._storage.documents.query(
            scope, DELIVERY, where={"channel": CHANNEL, "started_at": {"$gte": since}},
            limit=self.section.max_per_hour)
        return len(page.items) >= self.section.max_per_hour

    async def attempt(self, scope: Scope, delivery: Mapping[str, Any],
                      items: Sequence[Mapping[str, Any]], *, can_retry: bool) -> Attempt:
        """一次尝试（钥匙没就绪时调用是编程错误）。"""
        if self._keys is None:
            raise RuntimeError("推送钥匙还没就绪")
        locale = (await self._profiles.profile(scope)).locale
        return await self._fanout.attempt(scope, self._keys, delivery, items, locale=locale,
                                          can_retry=can_retry)


class PushHandle:
    """组合根里交出的端口：推送渠道在第一次 ``get()`` 时才造（存储要等应用打开之后才有）。

    只有段生效、且有联系地址时组合模块才交出它；通知线与 HTTP 看有没有它判断推送开没开。
    """

    def __init__(self, factory: Callable[[], WebPush]) -> None:
        """记下造推送渠道的函数。"""
        self._factory = factory
        self._push: WebPush | None = None

    def get(self) -> WebPush:
        """造（或取已造好的）推送渠道。"""
        if self._push is None:
            self._push = self._factory()
        return self._push


__all__ = ["CHANNEL", "RATE_WINDOW", "PushHandle", "WebPush"]
