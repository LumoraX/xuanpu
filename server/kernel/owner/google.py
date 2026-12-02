"""Google 登录的客户端：拼授权地址（PKCE）、换令牌、取公钥、校验 id_token。

::

    authorize_url → 跳去 Google 授权页（scope=openid email profile，S256）
    exchange      → 用授权码换 id_token；按 ``kid`` 在 JWKS 里选钥，校验 RS256 签名、``iss``、
                    ``aud``、过期（用注入的时钟，不用真实时间）与 ``nonce``，回 ``GoogleIdentity``

校验不过都抛 ``OAuthRejected``（401）；网络出错、5xx 抛 ``RuntimeUnavailableError``（503）。
授权码、令牌、``client_secret`` 与 PKCE 校验串不进异常文本。
"""

from __future__ import annotations

import hmac
from dataclasses import dataclass, field
from typing import TYPE_CHECKING, Any
from urllib.parse import urlencode

import httpx
import jwt

from server.kernel.errors import AuthenticationError, RuntimeUnavailableError

if TYPE_CHECKING:
    from collections.abc import Callable
    from datetime import datetime

AUTHORIZE_URL = "https://accounts.google.com/o/oauth2/v2/auth"
TOKEN_URL = "https://oauth2.googleapis.com/token"
JWKS_URL = "https://www.googleapis.com/oauth2/v3/certs"
ISSUERS = ("https://accounts.google.com", "accounts.google.com")
_LEEWAY_SECONDS = 60
_MAX_BODY = 256 * 1024


class OAuthRejected(AuthenticationError):
    """第三方登录没通过：state 不对、授权码被拒、令牌校验不过、飞书拒绝。"""

    code = "oauth_rejected"


@dataclass(frozen=True)
class GoogleIdentity:
    """Google 认出的身份：``subject`` 是稳定的 ``sub``；邮箱只有 ``email_verified`` 才可信。"""

    subject: str
    email: str | None
    email_verified: bool
    name: str | None = field(default=None)


class GoogleClient:
    """Google OpenID Connect 客户端；一个平台一个，用完调 ``aclose``。"""

    def __init__(self, client_id: str, client_secret: str, *,
                 transport: httpx.AsyncBaseTransport | None = None,
                 timeout_seconds: float = 10.0, clock: Callable[[], datetime]) -> None:
        """依赖经构造函数注入；不读环境代理，不跟随跳转。"""
        self._client_id = client_id
        self._client_secret = client_secret
        self._clock = clock
        self._http = httpx.AsyncClient(timeout=timeout_seconds, follow_redirects=False,
                                       transport=transport, trust_env=False)

    def authorize_url(self, *, redirect_uri: str, state: str, nonce: str,
                      code_challenge: str) -> str:
        """Google 授权页地址。"""
        query = urlencode({
            "client_id": self._client_id, "response_type": "code",
            "scope": "openid email profile", "redirect_uri": redirect_uri,
            "state": state, "nonce": nonce, "code_challenge": code_challenge,
            "code_challenge_method": "S256",
        })
        return f"{AUTHORIZE_URL}?{query}"

    async def exchange(self, *, code: str, redirect_uri: str, code_verifier: str,
                       nonce: str) -> GoogleIdentity:
        """用授权码换并校验 id_token。

        Raises:
            OAuthRejected: 授权码被拒，或 id_token 签名、签发者、受众、过期、nonce 不对。
            RuntimeUnavailableError: 网络出错或 Google 5xx。
        """
        body = await self._post_token(code, redirect_uri, code_verifier)
        id_token = body.get("id_token")
        if not isinstance(id_token, str) or not id_token:
            raise OAuthRejected("Google 没有返回身份令牌")
        claims = await self._verify(id_token)
        got = claims.get("nonce")
        if not isinstance(got, str) or not hmac.compare_digest(got.encode(), nonce.encode()):
            raise OAuthRejected("Google 身份令牌的 nonce 不符")
        sub = claims.get("sub")
        if not isinstance(sub, str) or not sub:
            raise OAuthRejected("Google 身份令牌缺 sub")
        email, name = claims.get("email"), claims.get("name")
        return GoogleIdentity(
            subject=sub, email=email if isinstance(email, str) else None,
            email_verified=claims.get("email_verified") is True,
            name=name if isinstance(name, str) else None)

    async def _post_token(self, code: str, redirect_uri: str,
                          code_verifier: str) -> dict[str, Any]:
        """向令牌端点换令牌。"""
        resp = await self._send("POST", TOKEN_URL, data={
            "grant_type": "authorization_code", "code": code, "redirect_uri": redirect_uri,
            "client_id": self._client_id, "client_secret": self._client_secret,
            "code_verifier": code_verifier})
        if 400 <= resp.status_code < 500:
            raise OAuthRejected("Google 拒绝了这次授权")
        return self._json(resp)

    async def _verify(self, id_token: str) -> dict[str, Any]:
        """按 ``kid`` 选公钥，校验签名、签发者、受众与过期，回声明。"""
        try:
            kid = jwt.get_unverified_header(id_token).get("kid")
        except jwt.PyJWTError as e:
            raise OAuthRejected("Google 身份令牌格式不对") from e
        jwks = self._json(await self._send("GET", JWKS_URL))
        keys = jwks.get("keys")
        match = [k for k in keys if isinstance(k, dict) and k.get("kid") == kid] \
            if isinstance(keys, list) else []
        if not match:
            raise OAuthRejected("Google 身份令牌的签名钥不认识")
        try:
            key = jwt.PyJWK(match[0]).key
            claims: dict[str, Any] = jwt.decode(
                id_token, key, algorithms=["RS256"], audience=self._client_id,
                issuer=list(ISSUERS), leeway=_LEEWAY_SECONDS,
                options={"require": ["exp", "iss", "aud"], "verify_exp": False,
                         "verify_iat": False, "verify_nbf": False})
        except (jwt.PyJWTError, ValueError) as e:
            raise OAuthRejected("Google 身份令牌校验不过") from e
        # 过期按注入的时钟判，免得测试与真实时间纠缠
        exp = claims["exp"]
        if not isinstance(exp, int | float) or exp + _LEEWAY_SECONDS < self._clock().timestamp():
            raise OAuthRejected("Google 身份令牌已过期")
        return claims

    async def _send(self, method: str, url: str, *,
                    data: dict[str, str] | None = None) -> httpx.Response:
        """发请求；网络错误与 5xx 统一成 503（文本不含请求内容）。"""
        try:
            resp = await self._http.request(method, url, data=data)
        except httpx.HTTPError as e:
            raise RuntimeUnavailableError("连不上 Google") from e
        if resp.status_code >= 500 or len(resp.content) > _MAX_BODY:
            raise RuntimeUnavailableError("Google 暂时不可用")
        return resp

    @staticmethod
    def _json(resp: httpx.Response) -> dict[str, Any]:
        """响应体必须是 JSON 对象。"""
        try:
            body = resp.json()
        except ValueError as e:
            raise RuntimeUnavailableError("Google 返回了看不懂的内容") from e
        if resp.status_code >= 400 or not isinstance(body, dict):
            raise RuntimeUnavailableError("Google 返回了看不懂的内容")
        return body

    async def aclose(self) -> None:
        """关掉连接。"""
        await self._http.aclose()


__all__ = ["AUTHORIZE_URL", "ISSUERS", "JWKS_URL", "TOKEN_URL", "GoogleClient",
           "GoogleIdentity", "OAuthRejected"]
