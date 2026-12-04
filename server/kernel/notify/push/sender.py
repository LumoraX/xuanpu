"""加密与一次发送（N6 设计稿第 5.3 节「每台的结果」）。

加密用 ``pywebpush.WebPusher.encode``（RFC 8291 的 ``aes128gcm``），签名用 ``py_vapid``；HTTP 用
``httpx.AsyncClient``——``pywebpush`` 自带的发送走同步 ``requests``，违反「不写同步阻塞 IO、长时操作
必须可取消」（设计稿第 7 节第 1 问）。连接 5 秒、整次 10 秒超时；不跟随重定向。直接经传输层发
（不经 ``httpx.AsyncClient``）：客户端会把完整请求地址记进 INFO 日志，而 endpoint 全文不能进日志。

推送服务的回应归成一台设备的结果：

| 回应 | 结果 |
| --- | --- |
| 201、202 | ``ok`` |
| 404、410 | ``gone``（订阅没了） |
| 403 | ``expired``（VAPID 不符，钥匙换过） |
| 429、500–599、连接失败、连接超时 | ``pending``（可重试；``Retry-After`` 至多 2 小时） |
| 读超时、请求发出后连接断开、整次超时 | ``unknown``（可能已送到，不重发） |
| 400、413 与其余 | ``failed``（不重试） |
"""

from __future__ import annotations

import base64
import hashlib
import logging
from dataclasses import dataclass
from email.utils import parsedate_to_datetime
from typing import TYPE_CHECKING, Literal

import anyio
import httpx
from pywebpush import WebPusher  # type: ignore[import-untyped]  # 该库无类型桩

if TYPE_CHECKING:
    from datetime import datetime

logger = logging.getLogger(__name__)

type TargetState = Literal["ok", "gone", "expired", "pending", "unknown", "failed"]

CONNECT_TIMEOUT = 5.0
"""连接超时（秒）。"""
TOTAL_TIMEOUT = 10.0
"""整次超时（秒）。"""
MAX_RETRY_AFTER = 7200
"""``Retry-After`` 至多听几秒。"""
HIGH_URGENCY = frozenset({"decision", "reminder"})
"""推送服务该尽快送的种类。"""


@dataclass(frozen=True)
class Target:
    """要推的一台设备：订阅号、endpoint 与浏览器给的两把钥匙（base64url）。"""

    subscription_id: str
    endpoint: str
    p256dh: str
    auth: str


@dataclass(frozen=True)
class SendResult:
    """一台设备这一次的结果。

    Attributes:
        state: 见模块说明的表。
        status: 推送服务的 HTTP 状态码；没拿到回应为 None。
        retry_after: 推送服务要求等的秒数（已截到 2 小时）；没给为 None。
        error: 短错误码（``http_503``、``connect``、``read_timeout``……）；成功为空串。
    """

    state: TargetState
    status: int | None
    retry_after: int | None
    error: str


def topic_for(tag: str) -> str:
    """``Topic`` 头：只能是 32 个以内的 base64url 字符；对 ``tag`` 再取一次哈希的前 22 个。"""
    digest = hashlib.sha256(tag.encode("utf-8")).digest()
    return base64.urlsafe_b64encode(digest).decode("ascii")[:22]


def encrypt(target: Target, plaintext: bytes) -> bytes:
    """按 RFC 8291 的 ``aes128gcm`` 加密给这台设备。"""
    pusher = WebPusher({"endpoint": target.endpoint,
                        "keys": {"p256dh": target.p256dh, "auth": target.auth}})
    return bytes(pusher.encode(plaintext, "aes128gcm")["body"])


def retry_after_seconds(value: str | None, now: datetime) -> int | None:
    """解 ``Retry-After``（秒数或 HTTP 日期）；截到 ``MAX_RETRY_AFTER``；解不了交回 None。"""
    if not value:
        return None
    text = value.strip()
    if text.isdigit():
        return min(int(text), MAX_RETRY_AFTER)
    try:
        when = parsedate_to_datetime(text)
    except (TypeError, ValueError):
        logger.warning("推送服务的 Retry-After 解不了，按缺省退避")
        return None
    return max(0, min(int((when - now).total_seconds()), MAX_RETRY_AFTER))


def classify(status: int, retry_after: int | None) -> SendResult:
    """按状态码归类一次回应。"""
    if status in (201, 202):
        return SendResult("ok", status, None, "")
    if status in (404, 410):
        return SendResult("gone", status, None, f"http_{status}")
    if status == 403:
        return SendResult("expired", status, None, "http_403")
    if status == 429 or 500 <= status <= 599:
        return SendResult("pending", status, retry_after, f"http_{status}")
    return SendResult("failed", status, None, f"http_{status}")


def new_client(transport: httpx.AsyncBaseTransport | None = None) -> httpx.AsyncBaseTransport:
    """发推送用的传输（连接池）；测试可注入假传输。用完 ``async with`` 关掉。"""
    return transport if transport is not None else httpx.AsyncHTTPTransport()


_TIMEOUT = httpx.Timeout(TOTAL_TIMEOUT, connect=CONNECT_TIMEOUT).as_dict()


async def _exchange(transport: httpx.AsyncBaseTransport,
                    request: httpx.Request) -> tuple[int, str | None]:
    """发一次请求、读完回应，交回状态码与 ``Retry-After`` 头。"""
    response = await transport.handle_async_request(request)
    try:
        await response.aread()
    finally:
        await response.aclose()
    return response.status_code, response.headers.get("Retry-After")


async def post(client: httpx.AsyncBaseTransport, target: Target, body: bytes, *,
               authorization: str, ttl: int, urgency: str, topic: str,
               now: datetime) -> SendResult:
    """发一次 ``POST endpoint`` 并归类结果；网络错误不往外抛。"""
    headers = {"TTL": str(ttl), "Urgency": urgency, "Topic": topic,
               "Content-Encoding": "aes128gcm", "Content-Type": "application/octet-stream",
               "Authorization": authorization}
    request = httpx.Request("POST", target.endpoint, content=body, headers=headers,
                            extensions={"timeout": _TIMEOUT})
    try:
        with anyio.fail_after(TOTAL_TIMEOUT):
            status, retry = await _exchange(client, request)
    except (httpx.ConnectError, httpx.ConnectTimeout, httpx.PoolTimeout):
        # 连不上：请求没发出去，可以重试
        return SendResult("pending", None, None, "connect")
    except (httpx.ReadTimeout, httpx.WriteTimeout, TimeoutError):
        # 请求可能已经交出去了：结果不明，不重发
        return SendResult("unknown", None, None, "read_timeout")
    except httpx.TransportError:
        # 请求发出后连接断开（协议错、读错）：同样结果不明
        return SendResult("unknown", None, None, "transport")
    return classify(status, retry_after_seconds(retry, now))


__all__ = ["HIGH_URGENCY", "MAX_RETRY_AFTER", "SendResult", "Target", "TargetState", "classify",
           "encrypt", "new_client", "post", "retry_after_seconds", "topic_for"]
