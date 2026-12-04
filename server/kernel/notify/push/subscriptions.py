"""推送订阅（N6 设计稿第 5.1、5.5 节）：集合 ``notify.push_subscription``，按主人作用域存。

文档：``{id, endpoint, p256dh, auth, endpoint_host, ua_hint, created_at, last_ok_at, fail_streak,
first_fail_at, last_error}``，标签 ``OWNER_LABEL``。``id = "psub_" + base32(sha256(endpoint))[:26]``：
同一 endpoint 再登记交回同一个 id、不发事件。

登记校验（不过一律 ``PushEndpointInvalid``，400 ``push_endpoint_invalid``）：``https``、端口缺省或
443、主机名在 ``endpoint_hosts`` 里（``*.`` 开头是子域通配）、解析出的每个地址都是公网地址、
``p256dh`` 是 65 字节未压缩 P-256 点、``auth`` 16 字节、endpoint ≤ 1024 字符；``ua_hint`` 只留可打印
字符、截到 40 个。主机白名单是契约三条之外的一道：推送服务就这几家，别的主机都是被塞进来的出网目标。

事件只带订阅号、主机名与浏览器提示，不带 endpoint 全文与钥匙。
"""

from __future__ import annotations

import base64
import hashlib
import ipaddress
import logging
import socket
from dataclasses import dataclass
from datetime import timedelta
from typing import TYPE_CHECKING, Any
from urllib.parse import urlsplit

import anyio
from cryptography.hazmat.primitives.asymmetric import ec

from server.kernel.errors import InvalidRequestError
from server.kernel.events.clock import format_utc, parse_utc
from server.kernel.notify import events as _events  # noqa: F401 —— 导入即登记 notify.*
from server.kernel.notify.push.vapid import b64url_decode
from server.kernel.scope import OWNER_LABEL
from server.kernel.storage.ports import NotFound, VersionConflict

if TYPE_CHECKING:
    from collections.abc import Awaitable, Callable, Iterable, Mapping
    from datetime import datetime

    from server.kernel.notify.push.sender import SendResult
    from server.kernel.scope import Scope
    from server.kernel.storage.ports import Document, Storage, UnitOfWork

logger = logging.getLogger(__name__)

COLLECTION = "notify.push_subscription"
"""订阅文档的集合。"""
MAX_ENDPOINT = 1024
"""endpoint 最长几个字符。"""
UA_HINT_CHARS = 40
"""浏览器提示最多留几个字符。"""
STALE_STREAK = 10
"""连续失败几次、且第一次失败早于 ``STALE_AGE``，就当它不会再好了。"""
STALE_AGE = timedelta(days=30)
"""长期失败的时长门槛。"""
_PAGE = 100
_ATTEMPTS = 5

type Resolver = Callable[[str, int], Awaitable[list[str]]]
"""主机名 → 解析出的地址（测试可注入）。"""


class PushEndpointInvalid(InvalidRequestError):  # noqa: N818 —— 契约稿第 13.1 节的名字
    """订阅登记不合格。"""

    code = "push_endpoint_invalid"


async def resolve_host(host: str, port: int) -> list[str]:
    """经 ``anyio.getaddrinfo`` 解析主机名，交回全部地址。"""
    infos = await anyio.getaddrinfo(host, port, type=socket.SOCK_STREAM)
    return [str(info[4][0]) for info in infos]


def subscription_id(endpoint: str) -> str:
    """订阅号：endpoint 的哈希（同一 endpoint 永远同一个号，不含 endpoint 内容）。"""
    digest = hashlib.sha256(endpoint.encode("utf-8")).digest()
    return "psub_" + base64.b32encode(digest).decode("ascii").lower()[:26]


def host_allowed(host: str, patterns: Iterable[str]) -> bool:
    """主机名是否在推送服务白名单里；``*.example.com`` 只认子域，不认 ``example.com`` 本身。"""
    host = host.lower().rstrip(".")
    for pattern in patterns:
        pattern = pattern.lower()
        if pattern.startswith("*."):
            if host.endswith(pattern[1:]) and host != pattern[2:]:
                return True
        elif host == pattern:
            return True
    return False


def clean_hint(text: str | None) -> str:
    """浏览器提示：只留可打印字符，截到 40 个。"""
    return "".join(c for c in (text or "") if c.isprintable())[:UA_HINT_CHARS]


def _check_keys(p256dh: str, auth: str) -> None:
    """``p256dh`` 是曲线上的 65 字节未压缩点，``auth`` 是 16 字节。"""
    try:
        point = b64url_decode(p256dh)
        secret = b64url_decode(auth)
    except ValueError as exc:
        raise PushEndpointInvalid("推送订阅的钥匙不是合法的 base64url") from exc
    if len(point) != 65 or point[0] != 4 or len(secret) != 16:
        raise PushEndpointInvalid("推送订阅的钥匙长度不对")
    try:
        ec.EllipticCurvePublicKey.from_encoded_point(ec.SECP256R1(), point)
    except ValueError as exc:
        raise PushEndpointInvalid("推送订阅的公钥不在 P-256 曲线上") from exc


async def validate(endpoint: str, p256dh: str, auth: str, *, hosts: Iterable[str],
                   resolve: Resolver) -> str:
    """校验一次登记，交回主机名；不合格抛 ``PushEndpointInvalid``。"""
    if len(endpoint) > MAX_ENDPOINT:
        raise PushEndpointInvalid("推送地址太长")
    parts = urlsplit(endpoint)
    try:
        port = parts.port
    except ValueError as exc:
        raise PushEndpointInvalid("推送地址的端口不合法") from exc
    host = (parts.hostname or "").lower()
    if parts.scheme != "https" or not host or port not in (None, 443) or parts.username:
        raise PushEndpointInvalid("推送地址必须是 443 端口的 https")
    if not host_allowed(host, hosts):
        raise PushEndpointInvalid("推送地址不是认得的推送服务")
    _check_keys(p256dh, auth)
    try:
        addresses = await resolve(host, 443)
    except OSError as exc:
        raise PushEndpointInvalid("推送地址解析不了") from exc
    if not addresses or not all(_is_public(a) for a in addresses):
        raise PushEndpointInvalid("推送地址解析到了内网地址")
    return host


def _is_public(address: str) -> bool:
    """解析出的地址是公网地址（排除内网、回环、链路本地、元数据地址）。"""
    try:
        return ipaddress.ip_address(address.split("%", 1)[0]).is_global
    except ValueError:
        return False


@dataclass(frozen=True)
class Registered:
    """一次登记的结果：订阅号，以及是不是新登记的（同一 endpoint 重来为假）。"""

    subscription_id: str
    created: bool


class SubscriptionStore:
    """按主人存取推送订阅。"""

    def __init__(self, storage: Storage, *, hosts: Iterable[str], max_devices: int,
                 now: Callable[[], datetime], resolve: Resolver = resolve_host) -> None:
        """注入存储、主机白名单、每人设备上限、时钟与解析器。"""
        self._storage = storage
        self._hosts = tuple(hosts)
        self._max = max_devices
        self._now = now
        self._resolve = resolve

    async def register(self, scope: Scope, *, endpoint: str, p256dh: str, auth: str,
                       ua_hint: str | None) -> Registered:
        """登记一台浏览器；满了挤掉最旧的一台。不合格抛 ``PushEndpointInvalid``。"""
        host = await validate(endpoint, p256dh, auth, hosts=self._hosts, resolve=self._resolve)
        sid = subscription_id(endpoint)
        existing = await self._storage.documents.get(scope, COLLECTION, sid)
        if existing is not None:
            await self._refresh_keys(scope, existing, p256dh, auth)
            return Registered(sid, False)
        hint = clean_hint(ua_hint)
        body = {"id": sid, "endpoint": endpoint, "p256dh": p256dh, "auth": auth,
                "endpoint_host": host, "ua_hint": hint, "created_at": format_utc(self._now()),
                "last_ok_at": None, "fail_streak": 0, "first_fail_at": None, "last_error": None}
        evict = await self._oldest_if_full(scope)
        try:
            async with self._storage.unit_of_work(scope) as uow:
                if evict is not None:
                    await self._delete(scope, uow, evict, "expired")
                await uow.documents.put(scope, COLLECTION, sid, body, label=OWNER_LABEL,
                                        expected_version=None)
                uow.events.append("notify.PushSubscribed", {
                    "subscription_id": sid, "endpoint_host": host, "ua_hint": hint},
                    label=OWNER_LABEL)
        except VersionConflict:
            # 同一 endpoint 同时登记了两次：另一边已建好，同一个号
            return Registered(sid, False)
        return Registered(sid, True)

    async def _refresh_keys(self, scope: Scope, doc: Document, p256dh: str, auth: str) -> None:
        """同一 endpoint 重来但钥匙换了：换上新钥匙（不发事件）。"""
        if doc.body["p256dh"] == p256dh and doc.body["auth"] == auth:
            return
        try:
            async with self._storage.unit_of_work(scope) as uow:
                await uow.documents.put(scope, COLLECTION, doc.id,
                                        {**doc.body, "p256dh": p256dh, "auth": auth},
                                        label=doc.label, expected_version=doc.version)
        except (VersionConflict, NotFound):
            # 同一台同时又登记了一次（钥匙由那一次写）或刚被删：以存储里的为准，下次推送自会核对
            logger.info("推送订阅 %s 换钥匙时被同时改过，以存着的为准", doc.id)

    async def _oldest_if_full(self, scope: Scope) -> Document | None:
        """已到上限时，最久没送达（没有就最早登记）的一台。"""
        docs = await self.list(scope)
        if len(docs) < self._max:
            return None
        return min(docs, key=lambda d: (d.body["last_ok_at"] or d.body["created_at"], d.id))

    async def list(self, scope: Scope) -> list[Document]:
        """这位主人的全部订阅（按登记时间）。"""
        docs: list[Document] = []
        after: str | None = None
        while True:
            page = await self._storage.documents.query(scope, COLLECTION, order_by="created_at",
                                                       limit=_PAGE, after=after)
            docs.extend(page.items)
            if page.next_after is None:
                return docs
            after = page.next_after

    async def count(self, scope: Scope) -> int:
        """这位主人登记了几台。"""
        return len(await self.list(scope))

    async def remove(self, scope: Scope, sid: str, reason: str) -> bool:
        """删一台并发 ``PushUnsubscribed``；不存在（或是别人的）交回假。"""
        for _ in range(_ATTEMPTS):
            doc = await self._storage.documents.get(scope, COLLECTION, sid)
            if doc is None:
                return False
            try:
                async with self._storage.unit_of_work(scope) as uow:
                    await self._delete(scope, uow, doc, reason)
            except (VersionConflict, NotFound):
                continue  # 同时被别处删了或改了：重读再试
            return True
        raise VersionConflict(f"推送订阅 {sid} 删除时争用过多")

    async def _delete(self, scope: Scope, uow: UnitOfWork, doc: Document, reason: str) -> None:
        """事务里删文档并发事件。"""
        await uow.documents.delete(scope, COLLECTION, doc.id, expected_version=doc.version)
        uow.events.append("notify.PushUnsubscribed", {"subscription_id": doc.id,
                                                      "reason": reason}, label=OWNER_LABEL)

    async def prune_stale(self, scope: Scope) -> int:
        """删掉长期失败的（连续 10 次、第一次失败早于 30 天），``reason="expired"``；交回删了几台。"""
        cutoff = self._now() - STALE_AGE
        removed = 0
        for doc in await self.list(scope):
            first = doc.body.get("first_fail_at")
            if (int(doc.body["fail_streak"]) >= STALE_STREAK and first is not None
                    and parse_utc(first) < cutoff):
                removed += int(await self.remove(scope, doc.id, "expired"))
        return removed

    async def apply(self, scope: Scope, results: Mapping[str, SendResult]) -> None:
        """按一次尝试的结果改订阅：``ok`` 清零，``gone``/``expired`` 删掉，其余记一次失败。"""
        now = format_utc(self._now())
        for sid, result in results.items():
            if result.state in ("gone", "expired"):
                await self.remove(scope, sid, "gone" if result.state == "gone" else "expired")
                continue
            doc = await self._storage.documents.get(scope, COLLECTION, sid)
            if doc is None:
                continue  # 发的同时主人删掉了
            await self._mark(scope, doc, result, now)

    async def _mark(self, scope: Scope, doc: Document, result: SendResult, now: str) -> None:
        """一台的成功或失败计数（带期望版本；冲突时这一次的计数让给别处，不重试）。"""
        body: dict[str, Any] = dict(doc.body)
        if result.state == "ok":
            body.update(last_ok_at=now, fail_streak=0, first_fail_at=None, last_error=None)
        else:
            body.update(fail_streak=int(body["fail_streak"]) + 1, last_error=result.error,
                        first_fail_at=body["first_fail_at"] or now)
        try:
            async with self._storage.unit_of_work(scope) as uow:
                await uow.documents.put(scope, COLLECTION, doc.id, body, label=doc.label,
                                        expected_version=doc.version)
        except (VersionConflict, NotFound):
            return  # 同时被删或被另一次结果改过：计数是度量，不为它重来


def public_view(doc: Document) -> dict[str, Any]:
    """对外的订阅形状（不含 endpoint 全文与钥匙）。"""
    body = doc.body
    return {"id": doc.id, "endpoint_host": body["endpoint_host"], "ua_hint": body["ua_hint"],
            "created_at": body["created_at"], "last_ok_at": body["last_ok_at"]}


__all__ = ["COLLECTION", "PushEndpointInvalid", "Registered", "SubscriptionStore", "clean_hint",
           "host_allowed", "public_view", "resolve_host", "subscription_id", "validate"]
