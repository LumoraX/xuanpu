"""飞书的出口白名单、OAuth 对接、响应检查，以及各来源共用的带授权请求。"""

from __future__ import annotations

from typing import TYPE_CHECKING, Any
from urllib.parse import urlencode

import httpx

from plugins.connections._common.errors import (
    SourceUnavailable,
    TokenRejected,
    UncertainWriteFailed,
    call_with_grant,
    raise_for_status,
)
from plugins.connections._common.oauth import Identity, InvalidGrant, TokenSet
from server.kernel.connectors.sources import SourceWriteFailed

if TYPE_CHECKING:
    from collections.abc import Iterable, Mapping, Sequence

    from plugins.connections._common.grants import Grant, GrantSource
    from plugins.connections._common.oauth import OAuthApp
    from server.kernel.scope import Scope

FEISHU_HOSTS = frozenset({"open.feishu.cn", "accounts.feishu.cn"})
"""出口白名单：飞书插件只许连这些主机。"""

AUTH_URL = "https://accounts.feishu.cn/open-apis/authen/v1/authorize"
TOKEN_URL = "https://open.feishu.cn/open-apis/authen/v2/oauth/token"
USERINFO_URL = "https://open.feishu.cn/open-apis/authen/v1/user_info"
API = "https://open.feishu.cn/open-apis"

BASE_SCOPES = ("offline_access",)
SCOPES: Mapping[str, tuple[str, ...]] = {
    "calendar": ("calendar:calendar",),
    "todo": ("task:task:write",),
    "contact": ("contact:contact:readonly", "search:user"),
    "mail": ("mail:user_mailbox.message:readonly",),
    "doc": ("drive:drive:readonly", "search:docs:read"),
    "message": ("im:message:readonly", "im:chat:readonly"),
    "self_message": (),  # 用应用身份（tenant_access_token）发，主人不需要授权用户范围
    # 第二版的发送能力（N1；核实见 docs/guides/app-verification.md 第 2.1 节）
    "mail_send": ("mail:user_mailbox.message:send",),
    "message_send": ("im:message", "im:message.send_as_user"),
    "calendar_invite": ("calendar:calendar",),
}
"""能力到授权范围（核对状况见任务报告）；基础范围另加。"""

TOKEN_CODES = frozenset({99991661, 99991663, 99991668, 99991677})
"""令牌类错误码：缺令牌、令牌无效、令牌过期等，刷新后重试一次。"""
RATE_LIMIT_CODE = 99991400
INVALID_GRANT_CODES = frozenset({20026, 20037, 20064, 20073})
"""刷新令牌无效、过期、被撤销、已被用过：只能让主人重新授权。"""

MAX_PAGES = 20
"""一次列表最多翻多少页；超过说明数据量或对方行为异常，宁可报错也不悄悄截断。"""


def _error_code(resp: httpx.Response) -> int | None:
    """尽力从响应体里读出 ``code``；读不出返回 None（只用于分流，不当成功）。"""
    try:
        body = resp.json()
    except ValueError:
        return None
    code = body.get("code") if isinstance(body, dict) else None
    return code if isinstance(code, int) else None


def check_feishu(resp: httpx.Response, *, write: bool) -> dict[str, Any]:
    """检查飞书响应：先看 HTTP 状态，再看响应体的 ``code``；返回响应体。

    令牌类的错误码（HTTP 400 或 200 都可能带）抛 ``TokenRejected``；限流可重试；
    其余非零码是读失败（``SourceUnavailable``）或写失败（``SourceWriteFailed``）。
    """
    if not resp.is_success:
        if _error_code(resp) in TOKEN_CODES:
            raise TokenRejected
        raise_for_status(resp, write=write)
    try:
        body = resp.json()
    except ValueError:
        body = None
    code = body.get("code") if isinstance(body, dict) else None
    if not isinstance(body, dict) or not isinstance(code, int):
        # 2xx 却读不出结果：写可能已生效，按结果不明报
        if write:
            raise UncertainWriteFailed(False, "飞书的响应格式不对，写入结果不明")
        raise SourceUnavailable("飞书的响应格式不对", retryable=False)
    if code == 0:
        return body
    if code in TOKEN_CODES:
        raise TokenRejected
    retryable = code == RATE_LIMIT_CODE
    if write:
        raise SourceWriteFailed(retryable, f"飞书拒绝了写入（错误码 {code}）")
    raise SourceUnavailable(f"飞书拒绝了读取（错误码 {code}）", retryable=retryable)


def data_of(body: dict[str, Any]) -> dict[str, Any]:
    """取响应体的 ``data``；没有就是空字典，不是字典说明格式不对。"""
    data = body.get("data")
    if data is None:
        return {}
    if not isinstance(data, dict):
        raise SourceUnavailable("飞书的响应格式不对", retryable=False)
    return data


class FeishuOAuth:
    """飞书的 OAuth 对接（实现 ``OAuthClient``）；``http`` 由外面给，已带出口白名单。

    刷新令牌每用一次就轮换：``refresh`` 返回的新 ``refresh_token`` 调用方必须存回。
    飞书没有用户令牌的撤销接口，``revoke`` 不发请求、返回 False。
    """

    provider = "feishu"

    def __init__(self, http: httpx.AsyncClient) -> None:
        """记下客户端。"""
        self._http = http

    def scopes_for(self, kinds: Iterable[str]) -> tuple[str, ...]:
        """基础范围加所请能力的范围；不是飞书的能力报错。"""
        out = list(BASE_SCOPES)
        for kind in kinds:
            if kind not in SCOPES:
                raise ValueError(f"飞书没有这一类能力：{kind}")
            out.extend(s for s in SCOPES[kind] if s not in out)
        return tuple(out)

    def authorize_url(self, app: OAuthApp, *, scopes: Sequence[str], state: str,
                      code_challenge: str) -> str:
        """授权地址：PKCE（S256）；范围里补上基础范围。"""
        wanted = [s for s in BASE_SCOPES if s not in scopes] + list(scopes)
        query = urlencode({
            "client_id": app.client_id, "redirect_uri": app.redirect_uri,
            "response_type": "code", "scope": " ".join(wanted), "state": state,
            "code_challenge": code_challenge, "code_challenge_method": "S256"})
        return f"{AUTH_URL}?{query}"

    async def exchange_code(self, app: OAuthApp, *, code: str, code_verifier: str) -> TokenSet:
        """用回调的 ``code`` 换令牌；``invalid_grant`` 抛 ``InvalidGrant``。"""
        return await self._token({
            "grant_type": "authorization_code", "code": code, "code_verifier": code_verifier,
            "client_id": app.client_id, "client_secret": app.client_secret,
            "redirect_uri": app.redirect_uri})

    async def refresh(self, app: OAuthApp, refresh_token: str) -> TokenSet:
        """刷新；返回的 ``refresh_token`` 是新的，旧的立即作废。"""
        return await self._token({
            "grant_type": "refresh_token", "refresh_token": refresh_token,
            "client_id": app.client_id, "client_secret": app.client_secret})

    async def revoke(self, app: OAuthApp, token: str) -> bool:
        """飞书没有撤销接口：不发请求，返回 False（调用方如实记下，请主人去飞书里移除授权）。"""
        return False

    async def identity(self, access_token: str) -> Identity:
        """这个令牌是谁：邮箱（没有则名字）做显示名；``owner_ids`` 以 open_id 打头，再加小写邮箱。"""
        try:
            resp = await self._http.get(USERINFO_URL,
                                        headers={"Authorization": f"Bearer {access_token}"})
        except httpx.TransportError as exc:
            raise SourceUnavailable("连不上飞书", retryable=True) from exc
        info = data_of(check_feishu(resp, write=False))
        open_id = info.get("open_id")
        if not isinstance(open_id, str) or not open_id:
            raise SourceUnavailable("飞书没有返回 open_id", retryable=False)
        email = info.get("email") or info.get("enterprise_email")
        account = email or info.get("name") or open_id
        owner_ids = (open_id, str(email).lower()) if email else (open_id,)
        return Identity(account=str(account), owner_ids=owner_ids)

    async def _post(self, body: Mapping[str, str], *, consumes_code: bool) -> httpx.Response:
        """JSON POST 令牌端点；换令牌超时算结果不明（``code`` 可能已被用掉）。"""
        try:
            return await self._http.post(TOKEN_URL, json=dict(body))
        except httpx.TimeoutException as exc:
            raise SourceUnavailable("飞书超时", retryable=True,
                                    uncertain=consumes_code) from exc
        except httpx.TransportError as exc:
            raise SourceUnavailable("连不上飞书", retryable=True) from exc

    async def _token(self, form: Mapping[str, str]) -> TokenSet:
        """调令牌端点并解析；``invalid_grant`` 与刷新令牌失效类错误码抛 ``InvalidGrant``。"""
        resp = await self._post(form, consumes_code=form["grant_type"] == "authorization_code")
        try:
            body = resp.json()
        except ValueError:
            body = None
        if not isinstance(body, dict):
            raise SourceUnavailable(f"换令牌失败（HTTP {resp.status_code}）",
                                    retryable=resp.status_code == 429 or resp.status_code >= 500)
        if body.get("error") == "invalid_grant" or body.get("code") in INVALID_GRANT_CODES:
            raise InvalidGrant("飞书说授权已失效")
        if not resp.is_success or body.get("code") != 0:
            raise SourceUnavailable(
                f"换令牌失败（HTTP {resp.status_code}，错误码 {body.get('code')}）",
                retryable=resp.status_code == 429 or resp.status_code >= 500)
        try:
            expires = body.get("expires_in")
            refresh = body.get("refresh_token")
            return TokenSet(access_token=body["access_token"],
                            refresh_token=str(refresh) if refresh else None,
                            expires_in=int(expires) if expires is not None else None,
                            scopes=tuple(str(body.get("scope", "")).split()))
        except (ValueError, KeyError, TypeError) as exc:
            # 报错信息不带响应内容：里面可能有令牌
            raise SourceUnavailable("飞书的令牌响应格式不对", retryable=False) from exc


class FeishuSession:
    """一次操作的会话：只向宿主取一次授权；令牌被拒才换新，之后各请求沿用新的。"""

    def __init__(self, http: httpx.AsyncClient, grants: GrantSource, scope: Scope) -> None:
        """记下客户端、授权来源与作用域。"""
        self._http = http
        self._grants = grants
        self._scope = scope
        self._current: Grant | None = None

    async def __call__(self, scope: Scope, *, refresh: bool = False) -> Grant:
        """作为 ``GrantSource`` 给 ``call_with_grant``：缓存当下授权，``refresh`` 才重取。"""
        if refresh or self._current is None:
            self._current = await self._grants(scope, refresh=refresh)
        return self._current

    async def grant(self) -> Grant:
        """这次操作当下的授权（例如要读 ``owner_ids``）。"""
        return await self(self._scope)

    async def request(self, method: str, path: str, *, write: bool = False,
                      params: Mapping[str, str | int] | None = None,
                      body: Any = None) -> dict[str, Any]:
        """发一次请求（令牌被拒会换授权重试一次）；返回响应的 ``data``。

        ``path`` 是 ``/open-apis`` 之后的部分，如 ``/task/v2/tasks``。
        """

        async def send(grant: Grant) -> dict[str, Any]:
            """用这份授权发出，并检查状态码与 ``code``。"""
            resp = await self._http.request(
                method, f"{API}{path}", params=dict(params) if params else None, json=body,
                headers={"Authorization": f"Bearer {grant.access_token}"})
            return data_of(check_feishu(resp, write=write))

        return await call_with_grant(self, self._scope, send, write=write)

    async def pages(self, path: str, key: str, *, params: Mapping[str, str | int],
                    limit: int | None = None) -> list[dict[str, Any]]:
        """跟着 ``has_more`` 与 ``page_token`` 翻页收集 ``key`` 下的条目；给了 ``limit`` 收够即停。

        超过页数上限抛 ``SourceUnavailable``，不悄悄截断。
        """
        out: list[dict[str, Any]] = []
        token: str | None = None
        for _ in range(MAX_PAGES):
            page_params = dict(params)
            if token:
                page_params["page_token"] = token
            data = await self.request("GET", path, params=page_params)
            out.extend(data.get(key) or [])
            more = bool(data.get("has_more"))
            token = data.get("page_token") if more else None
            if more and not token:
                raise SourceUnavailable("飞书说还有下一页却没给翻页令牌", retryable=False)
            if not more or (limit is not None and len(out) >= limit):
                return out if limit is None else out[:limit]
        raise SourceUnavailable(f"飞书的列表超过 {MAX_PAGES} 页，拒绝继续翻", retryable=False)


class FeishuApi:
    """各来源的共同底座：每次操作开一个会话。"""

    def __init__(self, http: httpx.AsyncClient, grants: GrantSource) -> None:
        """``http`` 已带出口白名单；``grants`` 由宿主注入。"""
        self._http = http
        self._grants = grants

    def session(self, scope: Scope) -> FeishuSession:
        """开一次操作的会话。"""
        return FeishuSession(self._http, self._grants, scope)

    async def request(self, scope: Scope, method: str, path: str, *, write: bool = False,
                      params: Mapping[str, str | int] | None = None,
                      body: Any = None) -> dict[str, Any]:
        """单请求的操作：开会话发一次。"""
        return await self.session(scope).request(method, path, write=write, params=params,
                                                 body=body)
