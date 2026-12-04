"""飞书的 OAuth 对接：授权地址、换令牌、刷新轮换、撤销、身份。"""

from __future__ import annotations

import json
from urllib.parse import parse_qs, urlsplit

import httpx
import pytest

from plugins.connections._common.errors import SourceUnavailable
from plugins.connections._common.http import make_client
from plugins.connections._common.oauth import InvalidGrant, OAuthApp, pkce_pair
from plugins.connections.feishu.client import FEISHU_HOSTS, SCOPES, FeishuOAuth
from tests.plugins.connections.fake_feishu import FakeFeishu

APP = OAuthApp("cid", "secret", "https://xp.example/v2/connections/feishu/callback")


def _oauth(fake: FakeFeishu) -> FeishuOAuth:
    """走出口白名单、传输是假飞书的 OAuth 客户端。"""
    return FeishuOAuth(make_client(FEISHU_HOSTS, timeout=5,
                                   transport=httpx.MockTransport(fake.handler)))


def test_authorize_url_params() -> None:
    """授权地址：accounts.feishu.cn、S256、带 offline_access 与所请类的范围。"""
    oauth = FeishuOAuth(make_client(FEISHU_HOSTS, timeout=5))
    _, challenge = pkce_pair()
    scopes = oauth.scopes_for(["calendar", "todo"])
    assert scopes == ("offline_access", "calendar:calendar", "task:task:write")
    url = oauth.authorize_url(APP, scopes=scopes, state="st1", code_challenge=challenge)
    parts = urlsplit(url)
    assert f"{parts.scheme}://{parts.netloc}{parts.path}" == (
        "https://accounts.feishu.cn/open-apis/authen/v1/authorize")
    q = {k: v[0] for k, v in parse_qs(parts.query).items()}
    assert q["code_challenge_method"] == "S256"
    assert q["code_challenge"] == challenge
    assert (q["state"], q["client_id"], q["redirect_uri"]) == ("st1", "cid", APP.redirect_uri)
    assert q["scope"].split() == list(scopes)
    assert "offline_access" in oauth.authorize_url(
        APP, scopes=["calendar:calendar"], state="s", code_challenge="c").replace("%3A", ":")


def test_scopes_table_and_unknown_kind() -> None:
    """七类能力加第二版三种发送能力都在范围表里；未知类报错；发给自己不要用户范围。"""
    assert set(SCOPES) == {"calendar", "todo", "contact", "mail", "doc", "message",
                           "self_message", "mail_send", "message_send", "calendar_invite"}
    oauth = FeishuOAuth(make_client(FEISHU_HOSTS, timeout=5))
    assert oauth.scopes_for(["self_message"]) == ("offline_access",)
    with pytest.raises(ValueError, match="gizmo"):
        oauth.scopes_for(["gizmo"])


async def test_exchange_sends_json_with_verifier() -> None:
    """换令牌：JSON、带 code_verifier 与应用凭据；回来有刷新令牌。"""
    fake = FakeFeishu()
    tokens = await _oauth(fake).exchange_code(APP, code="c0de", code_verifier="ver")
    assert tokens.refresh_token == "refresh-1"
    assert tokens.expires_in == 7200
    assert "offline_access" in tokens.scopes
    req = fake.requests[-1]
    assert req.url.host == "open.feishu.cn"
    assert req.headers["content-type"].startswith("application/json")
    form = json.loads(req.content)
    assert (form["grant_type"], form["code"], form["code_verifier"]) == (
        "authorization_code", "c0de", "ver")
    assert (form["client_id"], form["client_secret"]) == ("cid", "secret")


async def test_refresh_rotates_refresh_token() -> None:
    """刷新回来的新刷新令牌与旧的不同；旧的不能再用。"""
    fake = FakeFeishu()
    oauth = _oauth(fake)
    await oauth.exchange_code(APP, code="c", code_verifier="v")
    fresh = await oauth.refresh(APP, "refresh-1")
    assert fresh.refresh_token
    assert fresh.refresh_token != "refresh-1"
    assert fake.forms[-1]["grant_type"] == "refresh_token"
    again = await oauth.refresh(APP, fresh.refresh_token)
    assert again.refresh_token not in (None, "refresh-1", fresh.refresh_token)
    with pytest.raises(InvalidGrant):
        await oauth.refresh(APP, "refresh-1")


async def test_refresh_invalid_grant_raises() -> None:
    """``error=invalid_grant`` 或刷新令牌失效类错误码：抛 ``InvalidGrant``。"""
    fake = FakeFeishu()
    fake.refresh_result = {"error": "invalid_grant"}
    oauth = _oauth(fake)
    with pytest.raises(InvalidGrant):
        await oauth.refresh(APP, "dead")
    fake.refresh_result = {"code": 20037, "error": "invalid_request"}
    with pytest.raises(InvalidGrant):
        await oauth.refresh(APP, "expired")


async def test_revoke_returns_false_without_request() -> None:
    """飞书没有撤销接口：返回 False，不发请求。"""
    fake = FakeFeishu()
    assert await _oauth(fake).revoke(APP, "refresh-1") is False
    assert fake.calls == []


async def test_identity_owner_ids_has_open_id() -> None:
    """身份：``owner_ids[0]`` 是 open_id，其后是小写邮箱；显示名是邮箱。"""
    fake = FakeFeishu()
    ident = await _oauth(fake).identity("token-a")
    assert ident.owner_ids == ("ou_a", "a@x.com")
    assert ident.account == "A@x.com"
    fake.profiles["ou_b"] = {"open_id": "ou_b", "name": "乙"}
    ident_b = await _oauth(fake).identity("token-b")
    assert (ident_b.account, ident_b.owner_ids) == ("乙", ("ou_b",))


async def test_malformed_token_response_is_unavailable() -> None:
    """2xx 但缺 access_token：报 ``SourceUnavailable``，信息里没有响应内容。"""
    fake = FakeFeishu()
    fake.refresh_result = {"code": 0, "refresh_token": "SECRET-RT"}
    with pytest.raises(SourceUnavailable) as info:
        await _oauth(fake).refresh(APP, "rt")
    assert "SECRET" not in str(info.value)
    assert not info.value.retryable


async def test_exchange_timeout_is_uncertain_but_refresh_timeout_is_not() -> None:
    """换令牌超时：``code`` 可能已被用掉，算结果不明；刷新超时不算。"""
    fake = FakeFeishu()
    oauth = _oauth(fake)
    fake.fail_once("POST", "/oauth/token", httpx.ReadTimeout("slow"))
    with pytest.raises(SourceUnavailable) as info:
        await oauth.exchange_code(APP, code="c", code_verifier="v")
    assert info.value.uncertain
    fake.fail_once("POST", "/oauth/token", httpx.ReadTimeout("slow"))
    with pytest.raises(SourceUnavailable) as info2:
        await oauth.refresh(APP, "rt")
    assert not info2.value.uncertain
