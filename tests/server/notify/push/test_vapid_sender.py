"""VAPID 取钥与签名、加密与一次发送（N6 设计稿第 5.2、5.3 节，验收 1、10）。"""

from __future__ import annotations

import json
import logging
from datetime import UTC, datetime, timedelta

import httpx
import jwt
import pytest
from cryptography.hazmat.primitives.asymmetric import ec
from pydantic import SecretStr

from server.kernel.config_sections.v2_push import PushSection
from server.kernel.notify.push.payload import PAYLOAD_BYTES, build_payload
from server.kernel.notify.push.sender import (
    Target,
    classify,
    encrypt,
    new_client,
    post,
    retry_after_seconds,
    topic_for,
)
from server.kernel.notify.push.vapid import (
    VapidConfigError,
    load_keys,
    private_to_text,
    public_of,
    resolve_subject,
)
from tests.fakes.secrets import MemorySecretVault
from tests.server.notify.push.browsers import Browser, PushService, decode_b64

NOW = datetime(2026, 12, 8, 7, tzinfo=UTC)
ENDPOINT = "https://fcm.googleapis.com/fcm/send/abc"


async def test_vault_empty_generates_and_reuses() -> None:
    """保管库空：生成一把存进 operator；再取是同一把（重启后公钥相同）。"""
    vault = MemorySecretVault()
    first = await load_keys(PushSection(), vault, "mailto:ops@example.com")
    assert vault.writes == [("operator", "push-vapid-private", "notify.push")]
    again = await load_keys(PushSection(), vault, "mailto:ops@example.com")
    assert again.public_key == first.public_key
    assert len(decode_b64(first.public_key)) == 65


async def test_config_keys_used_and_mismatch_raises() -> None:
    """配置给了就用配置；公私钥不配对、只给公钥都报错。"""
    key = ec.generate_private_key(ec.SECP256R1())
    other = ec.generate_private_key(ec.SECP256R1())
    vault = MemorySecretVault()
    ok = PushSection(vapid_private_key=SecretStr(private_to_text(key)),
                     vapid_public_key=public_of(key))
    assert (await load_keys(ok, vault, "mailto:a@b.c")).public_key == public_of(key)
    assert vault.writes == []
    bad = PushSection(vapid_private_key=SecretStr(private_to_text(key)),
                      vapid_public_key=public_of(other))
    with pytest.raises(VapidConfigError):
        await load_keys(bad, vault, "mailto:a@b.c")
    with pytest.raises(VapidConfigError):
        await load_keys(PushSection(vapid_public_key=public_of(key)), vault, "mailto:a@b.c")


def test_resolve_subject() -> None:
    """联系地址：配置的优先；没有用 https 的对外地址；http 或没有就交回 None。"""
    assert resolve_subject(PushSection(vapid_subject="mailto:x@y.z"), None) == "mailto:x@y.z"
    assert resolve_subject(PushSection(), "https://xp.example.com/") == "https://xp.example.com"
    assert resolve_subject(PushSection(), "http://192.168.1.2:8000") is None
    assert resolve_subject(PushSection(), None) is None


async def test_jwt_verifies_with_public_key() -> None:
    """``Authorization``：JWT 能被公钥验过，``aud`` 是 endpoint 的源，``exp ≤ now + 12h``。"""
    keys = await load_keys(PushSection(), MemorySecretVault(), "mailto:ops@example.com")
    header = keys.authorization(ENDPOINT, NOW)
    assert header.startswith("vapid t=")
    token, k = header.removeprefix("vapid t=").split(",k=")
    assert k == keys.public_key
    claims = jwt.decode(token, keys.private_key.public_key(), algorithms=["ES256"],
                        audience="https://fcm.googleapis.com",
                        options={"verify_exp": False})
    assert claims["exp"] <= int((NOW + timedelta(hours=12)).timestamp())
    assert claims["sub"] == "mailto:ops@example.com"


def test_encrypt_roundtrip_512() -> None:
    """密文用浏览器私钥按 RFC 8291 解得开，明文恰 512 字节。"""
    browser = Browser(ENDPOINT)
    plain = build_payload(owner_id="own_a", delivery_id="ntf_1:web_push", subscription_id="psub_1",
                          items=[{"kind": "decision", "ref": "dec_1"}], locale="zh")
    target = Target("psub_1", ENDPOINT, browser.p256dh, browser.auth)
    out = browser.decrypt(encrypt(target, plain))
    assert len(out) == PAYLOAD_BYTES and json.loads(out)["b"] == "有 1 件事等你定"


@pytest.mark.parametrize(("status", "state"), [
    (201, "ok"), (202, "ok"), (404, "gone"), (410, "gone"), (403, "expired"),
    (429, "pending"), (500, "pending"), (503, "pending"), (400, "failed"), (413, "failed"),
    (301, "failed")])
def test_classify(status: int, state: str) -> None:
    """状态码归类表。"""
    assert classify(status, None).state == state


def test_retry_after() -> None:
    """``Retry-After``：秒数照用、截到 2 小时；HTTP 日期按当前算；空交回 None。"""
    assert retry_after_seconds("600", NOW) == 600
    assert retry_after_seconds("99999", NOW) == 7200
    assert retry_after_seconds("Tue, 08 Dec 2026 07:05:00 GMT", NOW) == 300
    assert retry_after_seconds(None, NOW) is None


async def test_retry_after_garbage_warns(caplog: pytest.LogCaptureFixture) -> None:
    """解不了的 ``Retry-After`` 记 WARNING、按缺省退避。"""
    with caplog.at_level(logging.WARNING):
        assert retry_after_seconds("soon", NOW) is None
    assert "Retry-After" in caplog.text


async def test_post_headers_and_network_errors() -> None:
    """发出去的头；连接失败可重试、读超时与断开结果不明。"""
    browser = Browser(ENDPOINT)
    service = PushService({ENDPOINT: [201, httpx.ConnectError("x"), httpx.ReadTimeout("x"),
                                      httpx.RemoteProtocolError("x"),
                                      httpx.Response(503, headers={"Retry-After": "600"})]})
    target = Target("psub_1", ENDPOINT, browser.p256dh, browser.auth)
    async with new_client(service.transport()) as client:
        results = [await post(client, target, b"x", authorization="vapid t=a,k=b", ttl=3600,
                              urgency="high", topic=topic_for("ntf_1:web_push"), now=NOW)
                   for _ in range(5)]
    assert [r.state for r in results] == ["ok", "pending", "unknown", "unknown", "pending"]
    assert results[4].retry_after == 600
    sent = service.requests[0]
    assert sent.headers["TTL"] == "3600" and sent.headers["Urgency"] == "high"
    assert sent.headers["Content-Encoding"] == "aes128gcm"
    assert len(sent.headers["Topic"]) == 22 and ":" not in sent.headers["Topic"]
