"""第三方登录的假服务端：Google（自带 RSA 钥与 JWKS）与飞书，都跑在 ``httpx.MockTransport`` 上。"""

from __future__ import annotations

import json
from typing import TYPE_CHECKING, Any

import httpx
import jwt
from cryptography.hazmat.primitives.asymmetric import rsa

from server.kernel.owner.google import ISSUERS, JWKS_URL, TOKEN_URL

if TYPE_CHECKING:
    from datetime import datetime

CLIENT_ID = "google-client-id"
KID = "key-1"


def _make_key() -> rsa.RSAPrivateKey:
    """生成一把测试用 RSA 钥。"""
    return rsa.generate_private_key(public_exponent=65537, key_size=2048)


_KEY = _make_key()
_OTHER_KEY = _make_key()


class FakeGoogle:
    """假 Google：令牌端点回一张按设置签的 id_token，JWKS 端点回公钥。

    ``nonce=None`` 时用请求里带回的那个会更真实，但令牌端点收不到 nonce，所以由测试设：
    ``start`` 之后从尝试里取出 nonce 填进来（见 ``OAuthHarness``）。
    """

    def __init__(self, now: datetime) -> None:
        """``now`` 是假时钟的当前时间，用来签 ``iat`` 与 ``exp``。"""
        self.now = now
        self.nonce = "nonce"
        self.sub = "g-sub-1"
        self.email: str | None = "me@x.com"
        self.email_verified = True
        self.name: str | None = "小玄"
        self.audience = CLIENT_ID
        self.expires_in = 3600
        self.sign_with_other_key = False
        self.reject_code = False
        self.requests: list[httpx.Request] = []

    def id_token(self) -> str:
        """按当前设置签一张 id_token。"""
        ts = int(self.now.timestamp())
        claims: dict[str, Any] = {
            "iss": ISSUERS[0], "aud": self.audience, "sub": self.sub, "nonce": self.nonce,
            "iat": ts, "exp": ts + self.expires_in, "email_verified": self.email_verified}
        if self.email is not None:
            claims["email"] = self.email
        if self.name is not None:
            claims["name"] = self.name
        key = _OTHER_KEY if self.sign_with_other_key else _KEY
        return jwt.encode(claims, key, algorithm="RS256", headers={"kid": KID})

    def handler(self, request: httpx.Request) -> httpx.Response:
        """模拟服务端。"""
        self.requests.append(request)
        url = str(request.url)
        if url == TOKEN_URL:
            if self.reject_code:
                return httpx.Response(400, json={"error": "invalid_grant"})
            return httpx.Response(200, json={"id_token": self.id_token(), "access_token": "a"})
        if url == JWKS_URL:
            jwk = json.loads(jwt.algorithms.RSAAlgorithm.to_jwk(_KEY.public_key()))
            jwk.update({"kid": KID, "alg": "RS256", "use": "sig"})
            return httpx.Response(200, json={"keys": [jwk]})
        return httpx.Response(404)

    @property
    def transport(self) -> httpx.MockTransport:
        """给 ``GoogleClient`` 用的传输。"""
        return httpx.MockTransport(self.handler)


class FakeFeishu:
    """假飞书：换令牌回 ``access_token``，取用户信息回 ``union_id``。"""

    OPEN = "https://open.feishu.test"
    ACCOUNTS = "https://accounts.feishu.test"

    def __init__(self) -> None:
        """默认一位已授权的员工。"""
        self.union_id = "on_1"
        self.name = "张三"
        self.token_status = 200
        self.token_body: dict[str, Any] = {"code": 0, "access_token": "u-token",
                                           "expires_in": 7200}

    def handler(self, request: httpx.Request) -> httpx.Response:
        """模拟服务端。"""
        if request.url.path == "/open-apis/authen/v2/oauth/token":
            return httpx.Response(self.token_status, json=self.token_body)
        data = {"name": self.name, "avatar_url": "", "open_id": "ou_1",
                "union_id": self.union_id, "tenant_key": "tk_acme"}
        return httpx.Response(200, json={"code": 0, "msg": "success", "data": data})

    @property
    def transport(self) -> httpx.MockTransport:
        """给 ``FeishuClient`` 用的传输。"""
        return httpx.MockTransport(self.handler)
