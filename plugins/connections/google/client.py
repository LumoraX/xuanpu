"""Google 的出口白名单、OAuth 对接，以及各来源共用的带授权请求。"""

from __future__ import annotations

from typing import TYPE_CHECKING, Any
from urllib.parse import urlencode

import httpx

from plugins.connections._common.errors import SourceUnavailable, call_with_grant, raise_for_status
from plugins.connections._common.oauth import Identity, InvalidGrant, TokenSet

if TYPE_CHECKING:
    from collections.abc import Iterable, Mapping, Sequence

    from plugins.connections._common.grants import Grant, GrantSource
    from plugins.connections._common.oauth import OAuthApp
    from server.kernel.scope import Scope

GOOGLE_HOSTS = frozenset({
    "accounts.google.com", "oauth2.googleapis.com", "openidconnect.googleapis.com",
    "www.googleapis.com", "tasks.googleapis.com", "people.googleapis.com",
    "gmail.googleapis.com"})
"""出口白名单：Google 插件只许连这些主机。"""

AUTH_URL = "https://accounts.google.com/o/oauth2/v2/auth"
TOKEN_URL = "https://oauth2.googleapis.com/token"
REVOKE_URL = "https://oauth2.googleapis.com/revoke"
USERINFO_URL = "https://openidconnect.googleapis.com/v1/userinfo"

BASE_SCOPES = ("openid", "email")
_AUTH = "https://www.googleapis.com/auth/"
KIND_SCOPES: dict[str, str] = {
    "calendar": _AUTH + "calendar.events",
    "todo": _AUTH + "tasks",
    "contact": _AUTH + "contacts.readonly",
    "mail": _AUTH + "gmail.readonly",
    "doc": _AUTH + "drive.readonly",
}
"""能力到授权范围；基础范围另加。"""


class GoogleOAuth:
    """Google 的 OAuth 对接（实现 ``OAuthClient``）；``http`` 由外面给，已带出口白名单。"""

    provider = "google"

    def __init__(self, http: httpx.AsyncClient) -> None:
        """记下客户端。"""
        self._http = http

    def scopes_for(self, kinds: Iterable[str]) -> tuple[str, ...]:
        """基础范围加所请能力的范围；不是 Google 的能力报错。"""
        out = list(BASE_SCOPES)
        for kind in kinds:
            if kind not in KIND_SCOPES:
                raise ValueError(f"Google 没有这一类能力：{kind}")
            if KIND_SCOPES[kind] not in out:
                out.append(KIND_SCOPES[kind])
        return tuple(out)

    def authorize_url(self, app: OAuthApp, *, scopes: Sequence[str], state: str,
                      code_challenge: str) -> str:
        """授权地址：离线、增量授权、PKCE（S256）；范围里补上基础范围。"""
        wanted = [s for s in BASE_SCOPES if s not in scopes] + list(scopes)
        query = urlencode({
            "client_id": app.client_id, "redirect_uri": app.redirect_uri,
            "response_type": "code", "scope": " ".join(wanted), "state": state,
            "access_type": "offline", "prompt": "consent", "include_granted_scopes": "true",
            "code_challenge": code_challenge, "code_challenge_method": "S256"})
        return f"{AUTH_URL}?{query}"

    async def exchange_code(self, app: OAuthApp, *, code: str, code_verifier: str) -> TokenSet:
        """用回调的 ``code`` 换令牌；``invalid_grant`` 抛 ``InvalidGrant``。"""
        return await self._token({
            "grant_type": "authorization_code", "code": code, "code_verifier": code_verifier,
            "client_id": app.client_id, "client_secret": app.client_secret,
            "redirect_uri": app.redirect_uri})

    async def refresh(self, app: OAuthApp, refresh_token: str) -> TokenSet:
        """刷新；对方没给新的刷新令牌时 ``refresh_token`` 为 None（沿用旧的）。"""
        return await self._token({
            "grant_type": "refresh_token", "refresh_token": refresh_token,
            "client_id": app.client_id, "client_secret": app.client_secret})

    async def revoke(self, app: OAuthApp, token: str) -> bool:
        """撤销；对方回 2xx 为 True，其余为 False（调用方如实记下，不挡断开）。"""
        resp = await self._post(REVOKE_URL, {"token": token})
        return resp.is_success

    async def identity(self, access_token: str) -> Identity:
        """这个令牌是谁：邮箱做显示名，小写后做主人身份。"""
        try:
            resp = await self._http.get(USERINFO_URL,
                                        headers={"Authorization": f"Bearer {access_token}"})
        except httpx.TransportError as exc:
            raise SourceUnavailable("连不上 Google", retryable=True) from exc
        raise_for_status(resp, write=False)
        email = resp.json().get("email")
        if not isinstance(email, str) or not email:
            raise SourceUnavailable("Google 没有返回邮箱", retryable=False)
        return Identity(account=email, owner_ids=(email.lower(),))

    async def _post(self, url: str, form: Mapping[str, str]) -> httpx.Response:
        """表单 POST；网络错误映射成 ``SourceUnavailable``。"""
        try:
            return await self._http.post(url, data=dict(form))
        except httpx.TransportError as exc:
            raise SourceUnavailable("连不上 Google", retryable=True) from exc

    async def _token(self, form: Mapping[str, str]) -> TokenSet:
        """调令牌端点并解析；``invalid_grant`` 抛 ``InvalidGrant``。"""
        resp = await self._post(TOKEN_URL, form)
        if not resp.is_success:
            try:
                error = resp.json().get("error")
            except ValueError:
                error = None
            if error == "invalid_grant":
                raise InvalidGrant("Google 说授权已失效")
            raise SourceUnavailable(f"换令牌失败（HTTP {resp.status_code}）",
                                    retryable=resp.status_code == 429 or resp.status_code >= 500)
        body = resp.json()
        expires = body.get("expires_in")
        return TokenSet(access_token=body["access_token"],
                        refresh_token=body.get("refresh_token"),
                        expires_in=int(expires) if expires is not None else None,
                        scopes=tuple(str(body.get("scope", "")).split()))


class GoogleApi:
    """各来源的共同底座：带授权发请求，状态码映射成端口异常。"""

    def __init__(self, http: httpx.AsyncClient, grants: GrantSource) -> None:
        """``http`` 已带出口白名单；``grants`` 由宿主注入。"""
        self._http = http
        self._grants = grants

    async def request(self, scope: Scope, method: str, url: str, *, write: bool = False,
                      params: Mapping[str, str | int] | None = None,
                      body: Any = None) -> httpx.Response:
        """发一次请求（令牌被拒会换授权重试一次）；非 2xx 抛约定的异常。"""

        async def send(grant: Grant) -> httpx.Response:
            """用这份授权发出，并映射状态码。"""
            resp = await self._http.request(
                method, url, params=dict(params) if params else None, json=body,
                headers={"Authorization": f"Bearer {grant.access_token}"})
            raise_for_status(resp, write=write)
            return resp

        return await call_with_grant(self._grants, scope, send, write=write)

    async def grant(self, scope: Scope) -> Grant:
        """当下的授权（只为读主人身份；请求本身仍走 ``request``）。"""
        return await self._grants(scope)
