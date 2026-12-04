"""发送插件共用件（第二版 N1）：由幂等键导出平台的去重号、署名接在正文后、把对方的回答分成三种结局。

三种结局（N1 稿第 5.7 节，处理函数据此记留痕）：

- 发成了：交回 ``SendReceipt``；
- 确定没发出去：抛 ``SendRejected``——对方明确拒绝（4xx 业务拒绝、权限不足、外部联系人受限）、
  连接根本没建起来、发之前要读的东西读不到；
- 结果不明：超时、5xx、发出后断线、2xx 却读不懂，原样抛 ``UncertainWriteFailed``，**从不重发**。
"""

from __future__ import annotations

import hashlib
from typing import TYPE_CHECKING

from plugins.connections._common.errors import (
    SourceUnavailable,
    TokenRejected,
    UncertainWriteFailed,
    call_with_grant,
    is_uncertain,
)
from server.kernel.connectors.outbound import SendRejected
from server.kernel.connectors.sources import SourceWriteFailed
from server.kernel.errors import NotFoundError, PermissionDeniedError

if TYPE_CHECKING:
    from collections.abc import Awaitable, Callable

    import httpx

    from plugins.connections._common.grants import Grant, GrantSource
    from server.kernel.scope import Scope


def key_digest(idempotency_key: str) -> str:
    """幂等键的 sha256 十六进制（64 位，只含 0-9a-f）。"""
    return hashlib.sha256(idempotency_key.encode("utf-8")).hexdigest()


def short_key(idempotency_key: str) -> str:
    """幂等键 sha256 的前 32 位：飞书 ``uuid``（≤ 50 字符）、``dedupe_key`` 与 ``Message-ID`` 用。"""
    return key_digest(idempotency_key)[:32]


def with_signature(text: str, signature: str, *, separator: str) -> str:
    """署名接在正文后：署名为空原样交回；正文为空只有署名。"""
    if not signature:
        return text
    if not text:
        return signature
    return f"{text}{separator}{signature}"


def check_send_status(resp: httpx.Response) -> None:
    """按 HTTP 状态分结局：2xx 返回；401 换令牌；5xx 结果不明；其余 4xx 是对方明确拒绝。"""
    status = resp.status_code
    if 200 <= status < 300:
        return
    if status == 401:
        raise TokenRejected
    if status >= 500:
        raise UncertainWriteFailed(True, f"对方出错（HTTP {status}），发送结果不明")
    raise rejection(status)


def rejection(status: int, platform_code: int | None = None) -> SendRejected:
    """对方明确拒绝的那种 ``SendRejected``：带平台错误码的按码记、不再试；单纯限流可以以后再试。"""
    if platform_code is not None:
        return SendRejected(f"platform_{platform_code}", retryable=False)
    if status == 429:
        return SendRejected("rate_limited", retryable=True)
    if status == 403:
        return SendRejected("forbidden", retryable=False)
    if status in (404, 410):
        return SendRejected("not_found", retryable=False)
    return SendRejected(f"http_{status}", retryable=False)


async def send_with_grant[T](grants: GrantSource, scope: Scope,
                             send: Callable[[Grant], Awaitable[T]]) -> T:
    """带授权发一次（令牌被拒换新再发一次）；确定没发出去的写失败改成 ``SendRejected``。

    结果不明的（超时、发出后断线）原样上抛；``ReauthRequired`` 原样上抛，由连接侧标重新授权。
    """
    try:
        return await call_with_grant(grants, scope, send, write=True)
    except SourceWriteFailed as exc:
        if is_uncertain(exc):
            raise
        raise SendRejected("unreachable", retryable=exc.retryable) from exc


async def read_before_send[T](read: Awaitable[T]) -> T:
    """发之前要读的东西（主日历、原邮件、原日程）：读不到就是确定没发，改成 ``SendRejected``。"""
    try:
        return await read
    except NotFoundError as exc:
        raise SendRejected("not_found", retryable=False) from exc
    except PermissionDeniedError as exc:
        raise SendRejected("forbidden", retryable=False) from exc
    except SourceUnavailable as exc:
        raise SendRejected("unreachable", retryable=exc.retryable) from exc
