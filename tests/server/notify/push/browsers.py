"""测试用的「浏览器」与「推送服务」：订阅钥匙、按 RFC 8291 解密、``httpx.MockTransport`` 的假推送服务。"""

from __future__ import annotations

import os
from dataclasses import dataclass, field
from typing import Any

import http_ece
import httpx
from cryptography.hazmat.primitives import serialization
from cryptography.hazmat.primitives.asymmetric import ec

from server.kernel.notify.push.vapid import b64url, b64url_decode


@dataclass
class Browser:
    """一台浏览器的推送订阅：自己的 P-256 钥匙与 16 字节 ``auth``。"""

    endpoint: str
    key: ec.EllipticCurvePrivateKey = field(
        default_factory=lambda: ec.generate_private_key(ec.SECP256R1()))
    auth_raw: bytes = field(default_factory=lambda: os.urandom(16))

    @property
    def p256dh(self) -> str:
        """未压缩公钥的 base64url。"""
        return b64url(self.key.public_key().public_bytes(
            serialization.Encoding.X962, serialization.PublicFormat.UncompressedPoint))

    @property
    def auth(self) -> str:
        """``auth`` 的 base64url。"""
        return b64url(self.auth_raw)

    def body(self, ua_hint: str = "Chrome on Mac") -> dict[str, Any]:
        """``POST /v2/push/subscriptions`` 的请求体。"""
        return {"endpoint": self.endpoint, "keys": {"p256dh": self.p256dh, "auth": self.auth},
                "ua_hint": ua_hint}

    def decrypt(self, content: bytes) -> bytes:
        """按 RFC 8291 解开推送正文。"""
        return bytes(http_ece.decrypt(content, private_key=self.key, auth_secret=self.auth_raw,
                                      version="aes128gcm"))


@dataclass
class PushService:
    """假推送服务：记下每次请求；按 endpoint 给的回应表（列表依次取，用完回 201）。"""

    replies: dict[str, list[Any]] = field(default_factory=dict)
    requests: list[httpx.Request] = field(default_factory=list)

    def handler(self, request: httpx.Request) -> httpx.Response:
        """``MockTransport`` 的处理函数；回应表里可以放状态码、``httpx.Response`` 或异常。"""
        self.requests.append(request)
        queue = self.replies.get(str(request.url), [])
        reply = queue.pop(0) if queue else 201
        if isinstance(reply, BaseException):
            raise reply
        if isinstance(reply, httpx.Response):
            return reply
        return httpx.Response(int(reply))

    def transport(self) -> httpx.MockTransport:
        """接到客户端上的传输。"""
        return httpx.MockTransport(self.handler)

    def to(self, endpoint: str) -> list[httpx.Request]:
        """发给某台的请求。"""
        return [r for r in self.requests if str(r.url) == endpoint]


def decode_b64(text: str) -> bytes:
    """测试里解 base64url。"""
    return b64url_decode(text)
