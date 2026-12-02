"""Google 客户端：id_token 的签名、受众、过期、nonce 校验与邮箱已验证标志。"""

from __future__ import annotations

from datetime import timedelta
from typing import TYPE_CHECKING

import pytest

from server.kernel.owner.google import GoogleClient, OAuthRejected
from tests.server.owner.oauth_fakes import CLIENT_ID, FakeGoogle

if TYPE_CHECKING:
    from tests.server.owner.conftest import AdjustableClock


def _setup(clock: AdjustableClock) -> tuple[FakeGoogle, GoogleClient]:
    """假 Google 与接到它的客户端。"""
    fake = FakeGoogle(clock())
    return fake, GoogleClient(CLIENT_ID, "secret", transport=fake.transport, clock=clock)


async def _exchange(client: GoogleClient, nonce: str = "nonce"):  # noqa: ANN202
    """走一遍换令牌。"""
    return await client.exchange(code="the-code", redirect_uri="https://x/cb",
                                 code_verifier="v" * 43, nonce=nonce)


async def test_valid_id_token_accepted(clock: AdjustableClock) -> None:
    """签名、受众、签发者、nonce 都对：回身份。"""
    _, client = _setup(clock)
    who = await _exchange(client)
    assert (who.subject, who.email, who.email_verified, who.name) == \
        ("g-sub-1", "me@x.com", True, "小玄")


async def test_wrong_nonce_rejected(clock: AdjustableClock) -> None:
    """nonce 不符。"""
    _, client = _setup(clock)
    with pytest.raises(OAuthRejected):
        await _exchange(client, nonce="other")


async def test_bad_signature_rejected(clock: AdjustableClock) -> None:
    """用别的钥签的令牌。"""
    fake, client = _setup(clock)
    fake.sign_with_other_key = True
    with pytest.raises(OAuthRejected):
        await _exchange(client)


async def test_wrong_audience_rejected(clock: AdjustableClock) -> None:
    """受众不是本应用。"""
    fake, client = _setup(clock)
    fake.audience = "someone-else"
    with pytest.raises(OAuthRejected):
        await _exchange(client)


async def test_expired_rejected(clock: AdjustableClock) -> None:
    """过期（按注入的时钟，超出 60 秒宽限）。"""
    fake, client = _setup(clock)
    clock.advance(timedelta(hours=2))
    with pytest.raises(OAuthRejected):
        await _exchange(client)
    assert fake.requests


async def test_unverified_email_reported(clock: AdjustableClock) -> None:
    """邮箱没验证：如实报告。"""
    fake, client = _setup(clock)
    fake.email_verified = False
    assert (await _exchange(client)).email_verified is False


async def test_code_rejected_by_google(clock: AdjustableClock) -> None:
    """令牌端点 4xx：拒绝，异常文本里没有授权码。"""
    fake, client = _setup(clock)
    fake.reject_code = True
    with pytest.raises(OAuthRejected) as e:
        await _exchange(client)
    assert "the-code" not in str(e.value)
