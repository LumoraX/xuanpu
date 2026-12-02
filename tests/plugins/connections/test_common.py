"""插件共用件的测试：PKCE、出口白名单、状态码映射、取授权重试、文本截断。"""

from __future__ import annotations

import base64
import hashlib
from typing import TYPE_CHECKING

import httpx
import pytest

from plugins.connections._common.errors import (
    SourceUnavailable,
    TokenRejected,
    call_with_grant,
    is_uncertain,
    parse_written,
    raise_for_status,
)
from plugins.connections._common.grants import Grant
from plugins.connections._common.http import AllowlistTransport, EgressBlocked, make_client
from plugins.connections._common.oauth import OAuthApp, TokenSet, pkce_pair
from plugins.connections._common.text import clip, join_summary
from server.kernel.connectors.sources import ReauthRequired, SourceWriteFailed
from server.kernel.errors import NotFoundError, PermissionDeniedError
from tests.fakes.scope import scope_for

if TYPE_CHECKING:
    from server.kernel.scope import Scope

A = scope_for("own_a")


def test_pkce_pair_s256() -> None:
    """challenge 是 verifier 的 SHA-256 的无填充 base64url；verifier 长度在 43–128。"""
    verifier, challenge = pkce_pair()
    assert 43 <= len(verifier) <= 128
    digest = hashlib.sha256(verifier.encode("ascii")).digest()
    assert challenge == base64.urlsafe_b64encode(digest).decode("ascii").rstrip("=")
    assert "=" not in challenge
    assert pkce_pair()[0] != verifier


async def test_allowlist_blocks_other_host_and_http() -> None:
    """``http://`` 与白名单外的主机一律拒绝，内层传输一次都不调用。"""
    calls: list[httpx.Request] = []

    def handler(request: httpx.Request) -> httpx.Response:
        """记下请求并回 200。"""
        calls.append(request)
        return httpx.Response(200, json={"ok": True})

    client = make_client(frozenset({"api.example.com"}), timeout=5.0,
                         transport=httpx.MockTransport(handler))
    async with client:
        with pytest.raises(EgressBlocked):
            await client.get("http://api.example.com/x")
        with pytest.raises(EgressBlocked):
            await client.get("https://evil.example.org/x")
        assert calls == []
        resp = await client.get("https://api.example.com/x")
    assert resp.status_code == 200
    assert len(calls) == 1
    assert isinstance(EgressBlocked("x"), PermissionDeniedError)
    assert EgressBlocked.code == "egress_blocked"
    assert isinstance(AllowlistTransport(frozenset({"a.com"})), httpx.AsyncBaseTransport)


def _resp(status: int) -> httpx.Response:
    """造一个只有状态码的响应。"""
    return httpx.Response(status, request=httpx.Request("GET", "https://api.example.com/x"))


@pytest.mark.parametrize("status", [200, 204])
@pytest.mark.parametrize("write", [False, True])
def test_raise_for_status_ok(status: int, write: bool) -> None:
    """2xx 不抛。"""
    raise_for_status(_resp(status), write=write)


@pytest.mark.parametrize("write", [False, True])
def test_raise_for_status_common(write: bool) -> None:
    """401 与 404、410 读写同一个映射。"""
    with pytest.raises(TokenRejected):
        raise_for_status(_resp(401), write=write)
    for status in (404, 410):
        with pytest.raises(NotFoundError):
            raise_for_status(_resp(status), write=write)


@pytest.mark.parametrize(("status", "retryable", "uncertain"),
                         [(429, True, False), (500, True, True), (503, True, True),
                          (400, False, False), (403, False, False), (409, False, False)])
def test_raise_for_status_write(status: int, retryable: bool, uncertain: bool) -> None:
    """写：429 与 5xx 可重试（5xx 结果不明），其余 4xx 不可重试。"""
    with pytest.raises(SourceWriteFailed) as info:
        raise_for_status(_resp(status), write=True)
    assert info.value.retryable is retryable
    assert is_uncertain(info.value) is uncertain


@pytest.mark.parametrize(("status", "retryable"),
                         [(429, True), (500, True), (502, True), (400, False), (422, False)])
def test_raise_for_status_read(status: int, retryable: bool) -> None:
    """读：429 与 5xx 是暂时不可用，其余 4xx 不可重试；都不带结果不明。"""
    with pytest.raises(SourceUnavailable) as info:
        raise_for_status(_resp(status), write=False)
    assert info.value.retryable is retryable
    assert info.value.code == "source_unavailable"
    assert info.value.status == 503
    assert not is_uncertain(info.value)


def test_raise_for_status_read_403_is_permission_denied() -> None:
    """读遇到 403：没有权限。"""
    with pytest.raises(PermissionDeniedError):
        raise_for_status(_resp(403), write=False)


class _Grants:
    """记下每次取授权的调用，刷新后换新令牌。"""

    def __init__(self) -> None:
        """空记录。"""
        self.calls: list[bool] = []

    async def __call__(self, scope: Scope, *, refresh: bool = False) -> Grant:
        """第一次给旧令牌，``refresh=True`` 给新令牌。"""
        self.calls.append(refresh)
        token = "new" if refresh else "old"
        return Grant("con_1", token, ("ou_1",), "me@example.com")


async def test_call_with_grant_refreshes_once_then_reauth() -> None:
    """第一次被拒、刷新后成功；两次都被拒抛 ``ReauthRequired``。"""
    grants = _Grants()
    seen: list[str] = []

    async def send(grant: Grant) -> str:
        """旧令牌被拒，新令牌成功。"""
        seen.append(grant.access_token)
        if grant.access_token == "old":
            raise TokenRejected
        return "ok"

    assert await call_with_grant(grants, A, send, write=False) == "ok"
    assert grants.calls == [False, True]
    assert seen == ["old", "new"]

    again = _Grants()

    async def always_rejected(grant: Grant) -> str:
        """总是被拒。"""
        raise TokenRejected

    with pytest.raises(ReauthRequired) as info:
        await call_with_grant(again, A, always_rejected, write=True)
    assert info.value.connection_id == "con_1"
    assert again.calls == [False, True]


async def test_timeout_is_uncertain() -> None:
    """超时：写抛带 uncertain 的 ``SourceWriteFailed``；读抛带 uncertain 的 ``SourceUnavailable``；其它传输错误不带。"""
    async def timeout(grant: Grant) -> str:
        """读超时。"""
        raise httpx.ReadTimeout("slow")

    async def broken(grant: Grant) -> str:
        """连不上。"""
        raise httpx.ConnectError("down")

    with pytest.raises(SourceWriteFailed) as w:
        await call_with_grant(_Grants(), A, timeout, write=True)
    assert w.value.retryable
    assert is_uncertain(w.value)
    with pytest.raises(SourceUnavailable) as r:
        await call_with_grant(_Grants(), A, timeout, write=False)
    assert r.value.retryable
    assert is_uncertain(r.value)
    with pytest.raises(SourceWriteFailed) as w2:
        await call_with_grant(_Grants(), A, broken, write=True)
    assert w2.value.retryable
    assert not is_uncertain(w2.value)
    with pytest.raises(SourceUnavailable) as r2:
        await call_with_grant(_Grants(), A, broken, write=False)
    assert not is_uncertain(r2.value)


async def test_dropped_after_send_is_uncertain_write() -> None:
    """发出之后连接断了：写结果不明（可能已生效）；读只是可重试的读失败。"""
    async def dropped(grant: Grant) -> str:
        """对方中途断开。"""
        raise httpx.ReadError("reset")

    with pytest.raises(SourceWriteFailed) as w:
        await call_with_grant(_Grants(), A, dropped, write=True)
    assert is_uncertain(w.value)
    with pytest.raises(SourceUnavailable) as r:
        await call_with_grant(_Grants(), A, dropped, write=False)
    assert r.value.retryable


def test_parse_written_maps_bad_body_to_uncertain() -> None:
    """写成功后的响应读不懂：``UncertainWriteFailed``；读得懂原样返回。"""
    assert parse_written(lambda: 1) == 1
    with pytest.raises(SourceWriteFailed) as info:
        parse_written(lambda: {}["event"])
    assert is_uncertain(info.value)


def test_source_unavailable_uncertain_kwarg() -> None:
    """``SourceUnavailable`` 的 uncertain 默认假。"""
    assert not is_uncertain(SourceUnavailable("x", retryable=False))
    assert is_uncertain(SourceUnavailable("x", retryable=True, uncertain=True))


def test_clip() -> None:
    """压空白、按字符截断、超出加省略号。"""
    assert clip("a  b\n\tc", 100) == "a b c"
    long = clip("字" * 5000, 300)
    assert len(long) == 301
    assert long.endswith("…")
    assert clip("短", 300) == "短"
    assert clip("x" * 300, 300) == "x" * 300


def test_join_summary() -> None:
    """去空、用「 · 」连接。"""
    assert join_summary("标题", None, "", "  ", "来自 张三") == "标题 · 来自 张三"
    assert join_summary(None, "") == ""


def test_secrets_not_in_repr() -> None:
    """令牌与应用密钥不出现在 repr 里（日志、pytest 差异都不会带出）。"""
    grant = Grant("con_1", "tok-secret-1", ("ou_1",), "me")
    app = OAuthApp("cid", "app-secret-2", "https://x/cb")
    tokens = TokenSet("tok-secret-3", "refresh-secret-4", 3600, ("a",))
    text = repr(grant) + repr(app) + repr(tokens)
    for secret in ("tok-secret-1", "app-secret-2", "tok-secret-3", "refresh-secret-4"):
        assert secret not in text


async def test_client_keeps_no_cookies() -> None:
    """共用客户端不存对方种下的 Cookie，下一次请求不带。"""
    seen: list[str | None] = []

    def handler(request: httpx.Request) -> httpx.Response:
        """第一次种 Cookie，之后记下请求带没带。"""
        seen.append(request.headers.get("cookie"))
        return httpx.Response(200, headers={"set-cookie": "sid=owner-a; Path=/; Secure"})

    async with make_client(frozenset({"api.example.com"}), timeout=5,
                           transport=httpx.MockTransport(handler)) as client:
        await client.get("https://api.example.com/a")
        await client.get("https://api.example.com/b")
        assert len(client.cookies) == 0
    assert seen == [None, None]
