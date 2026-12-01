"""Google 的 OAuth 对接：授权地址、换令牌、刷新、撤销、身份。"""

from __future__ import annotations

from urllib.parse import parse_qs, urlsplit

import httpx
import pytest

from plugins.connections._common.http import make_client
from plugins.connections._common.oauth import InvalidGrant, OAuthApp, pkce_pair
from plugins.connections.google.client import GOOGLE_HOSTS, GoogleOAuth
from tests.plugins.connections.fake_google import FakeGoogle

APP = OAuthApp("cid", "secret", "https://xp.example/v2/connections/google/callback")


def _oauth(fake: FakeGoogle) -> GoogleOAuth:
    """走出口白名单、传输是假 Google 的 OAuth 客户端。"""
    return GoogleOAuth(make_client(GOOGLE_HOSTS, timeout=5,
                                   transport=httpx.MockTransport(fake.handler)))


def test_authorize_url_params() -> None:
    """授权地址：S256、离线、增量授权；只带所请类的范围加基础范围。"""
    oauth = GoogleOAuth(make_client(GOOGLE_HOSTS, timeout=5))
    _, challenge = pkce_pair()
    scopes = oauth.scopes_for(["mail"])
    assert scopes == ("openid", "email", "https://www.googleapis.com/auth/gmail.readonly")
    url = oauth.authorize_url(APP, scopes=scopes, state="st1", code_challenge=challenge)
    parts = urlsplit(url)
    assert f"{parts.scheme}://{parts.netloc}{parts.path}" == (
        "https://accounts.google.com/o/oauth2/v2/auth")
    q = {k: v[0] for k, v in parse_qs(parts.query).items()}
    assert q["response_type"] == "code"
    assert q["access_type"] == "offline"
    assert q["prompt"] == "consent"
    assert q["include_granted_scopes"] == "true"
    assert q["code_challenge_method"] == "S256"
    assert q["code_challenge"] == challenge
    assert q["state"] == "st1"
    assert q["client_id"] == "cid"
    assert q["redirect_uri"] == APP.redirect_uri
    assert q["scope"].split() == list(scopes)


def test_scopes_for_all_kinds() -> None:
    """五类能力的范围值；未知类报错。"""
    oauth = GoogleOAuth(make_client(GOOGLE_HOSTS, timeout=5))
    got = oauth.scopes_for(["calendar", "todo", "contact", "mail", "doc"])
    base = "https://www.googleapis.com/auth/"
    assert got == ("openid", "email", base + "calendar.events", base + "tasks",
                   base + "contacts.readonly", base + "gmail.readonly", base + "drive.readonly")
    with pytest.raises(ValueError, match="message"):
        oauth.scopes_for(["message"])


async def test_exchange_refresh_revoke_identity() -> None:
    """换令牌带 code_verifier；刷新不带新刷新令牌；撤销返回 True；身份邮箱转小写。"""
    fake = FakeGoogle()
    fake.token_owner = "Boss@X.com"
    oauth = _oauth(fake)
    tokens = await oauth.exchange_code(APP, code="c0de", code_verifier="ver")
    assert tokens.refresh_token == "refresh-1"
    assert tokens.expires_in == 3599
    assert "openid" in tokens.scopes
    form = fake.forms[-1]
    assert (form["grant_type"], form["code"], form["code_verifier"]) == (
        "authorization_code", "c0de", "ver")
    assert (form["client_id"], form["client_secret"], form["redirect_uri"]) == (
        "cid", "secret", APP.redirect_uri)
    ident = await oauth.identity(tokens.access_token)
    assert ident.account == "Boss@X.com"
    assert ident.owner_ids == ("boss@x.com",)
    fresh = await oauth.refresh(APP, "refresh-1")
    assert fresh.refresh_token is None
    assert fake.forms[-1]["grant_type"] == "refresh_token"
    assert fake.forms[-1]["refresh_token"] == "refresh-1"
    assert await oauth.revoke(APP, "refresh-1") is True
    assert fake.forms[-1] == {"path": "/revoke", "token": "refresh-1"}


async def test_refresh_invalid_grant_raises() -> None:
    """对方回 invalid_grant：刷新与换令牌都抛 ``InvalidGrant``。"""
    fake = FakeGoogle()
    fake.refresh_result = {"error": "invalid_grant"}
    oauth = _oauth(fake)
    with pytest.raises(InvalidGrant):
        await oauth.refresh(APP, "dead")
    with pytest.raises(InvalidGrant):
        await oauth.exchange_code(APP, code="x", code_verifier="v")
