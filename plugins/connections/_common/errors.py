"""对方的响应与网络错误，统一映射成端口约定的异常。"""

from __future__ import annotations

from typing import TYPE_CHECKING

import httpx

from server.kernel.connectors.sources import ReauthRequired, SourceWriteFailed
from server.kernel.errors import NotFoundError, PermissionDeniedError, PlatformError

if TYPE_CHECKING:
    from collections.abc import Awaitable, Callable

    from plugins.connections._common.grants import Grant, GrantSource
    from server.kernel.scope import Scope


class TokenRejected(Exception):  # noqa: N818 —— 对方说令牌不对
    """对方说令牌不对（401 或飞书的令牌类错误码）：刷新后再试一次。"""


class SourceUnavailable(PlatformError):  # noqa: N818 —— 与 SourceWriteFailed 对称
    """读对方失败；``uncertain`` 只在超时这类没有拿到答复的情形为真。"""

    code = "source_unavailable"
    status = 503

    def __init__(self, message: str, *, retryable: bool, uncertain: bool = False) -> None:
        """记下能不能重试、结果是否不明。"""
        super().__init__(message)
        self.retryable = retryable
        self.uncertain = uncertain


def is_uncertain(exc: BaseException) -> bool:
    """这个失败是否「结果不明」（写可能已生效，不得自动重发）。"""
    return bool(getattr(exc, "uncertain", False))


class UncertainWriteFailed(SourceWriteFailed):
    """写失败且结果不明（超时、5xx）：写可能已生效，不得自动重发。"""

    uncertain = True


class WriteConflict(SourceWriteFailed):
    """写时对方回 409（如自定义 id 已被占用）；仍是不可重试的 ``SourceWriteFailed``。"""


def _write_failed(retryable: bool, message: str, *, uncertain: bool) -> SourceWriteFailed:
    """造写失败异常，按需用结果不明的子类。"""
    if uncertain:
        return UncertainWriteFailed(retryable, message)
    return SourceWriteFailed(retryable, message)


def parse_written[T](parse: Callable[[], T]) -> T:
    """解析写成功（2xx）之后的响应；读不懂按「结果不明」报，不当作没写进去。

    对方已经回了成功，这次写多半已生效：响应缺字段、类型不对时抛 ``UncertainWriteFailed``，
    闸门据此记 ``unknown``、不自动重发，免得重发出第二条。
    """
    try:
        return parse()
    except (KeyError, TypeError, ValueError, AttributeError) as exc:
        raise UncertainWriteFailed(False, "对方回了成功，但响应读不懂，写入结果不明") from exc


def raise_for_status(resp: httpx.Response, *, write: bool) -> None:
    """按状态码抛约定的异常；2xx 返回。"""
    status = resp.status_code
    if 200 <= status < 300:
        return
    if status == 401:
        raise TokenRejected
    if status in (404, 410):
        raise NotFoundError("对方已没有这条")
    transient = status == 429 or status >= 500
    if write and status == 409:
        raise WriteConflict(False, "对方说这条已存在（HTTP 409）")
    if write:
        raise _write_failed(transient, f"对方拒绝了写入（HTTP {status}）",
                            uncertain=status >= 500)
    if transient:
        raise SourceUnavailable(f"对方暂时不可用（HTTP {status}）", retryable=True)
    if status == 403:
        raise PermissionDeniedError("对方没有放行这次读取")
    raise SourceUnavailable(f"对方拒绝了读取（HTTP {status}）", retryable=False)


async def _send_once[T](grant: Grant, send: Callable[[Grant], Awaitable[T]], *,
                        write: bool) -> T:
    """发一次，把网络层错误映射成端口异常（``TokenRejected`` 原样抛出）。"""
    try:
        return await send(grant)
    except httpx.TimeoutException as exc:
        if write:
            raise _write_failed(True, "对方超时，结果不明", uncertain=True) from exc
        raise SourceUnavailable("对方超时", retryable=True, uncertain=True) from exc
    except httpx.ConnectError as exc:
        # 连接没建起来，请求一个字节都没发出：确定没写进去
        if write:
            raise _write_failed(True, "连不上对方", uncertain=False) from exc
        raise SourceUnavailable("连不上对方", retryable=True) from exc
    except httpx.TransportError as exc:
        # 发出之后断了（读写中断、协议错）：写可能已生效，按结果不明报
        if write:
            raise _write_failed(True, "和对方的连接中断，结果不明", uncertain=True) from exc
        raise SourceUnavailable("和对方的连接中断", retryable=True) from exc


async def call_with_grant[T](grants: GrantSource, scope: Scope,
                             send: Callable[[Grant], Awaitable[T]], *, write: bool) -> T:
    """取授权发一次；令牌被拒就换新授权再发一次，仍被拒则要主人重新授权。"""
    grant = await grants(scope)
    try:
        return await _send_once(grant, send, write=write)
    except TokenRejected:
        fresh = await grants(scope, refresh=True)
        try:
            return await _send_once(fresh, send, write=write)
        except TokenRejected as exc:
            raise ReauthRequired(fresh.connection_id) from exc
