"""第三方登录（Google、飞书）的流程：发起、回调认人、注册与挂上。

::

    start     → 生成 state、PKCE 校验串与 nonce，尝试存库（state 只存摘要，10 分钟），回授权页地址
                和要写进 cookie 的 state
    callback  → state 必须与 cookie 一致且尝试没用过、没过期、provider 相符（尝试一次性，取即删）；
                换身份后：
                  link   挂到当前主人（已属别人 ``LoginTaken``，已属自己算成功）并追加事件
                  login  已有就开会话；没有就走与口令注册同一套策略（``admit_signup``），再查
                         Google 已验证邮箱是否被口令登录占用（占用拒绝，不自动合并），再注册

**不自动合并**：邮箱相同不等于同一个人的账号，口令主人要先登录再在设置里挂上 Google。
授权码、令牌、state 不进异常文本与日志。
"""

from __future__ import annotations

import hmac
import secrets
from dataclasses import dataclass, field, replace
from typing import TYPE_CHECKING, Literal

from server.kernel.errors import (
    ConflictError,
    InvalidRequestError,
    NotFoundError,
    RuntimeUnavailableError,
)
from server.kernel.owner.accounts import PLACEHOLDER_OWNER
from server.kernel.owner.deferred import Deferred, resolve
from server.kernel.owner.directory import LoginTaken
from server.kernel.owner.domain import OAUTH_TTL, LoginMethod, OAuthAttempt
from server.kernel.owner.google import GoogleClient, OAuthRejected  # noqa: TC001
from server.kernel.owner.identity.cookies import login_token_hash
from server.kernel.owner.identity.feishu import (
    FeishuClient,  # noqa: TC001
    FeishuError,
    code_challenge,
    new_code_verifier,
)
from server.kernel.owner.profiles import DEFAULT_LOCALE, DEFAULT_TIMEZONE
from server.kernel.scope import OWNER_LABEL

if TYPE_CHECKING:
    from collections.abc import Callable
    from datetime import datetime

    from server.kernel.owner.accounts import AccountsSettings, OwnerAccounts, SignedIn
    from server.kernel.owner.directory import OwnerDirectory
    from server.kernel.owner.domain import OneTimeToken
    from server.kernel.scope import OwnerId, ScopeIssuer
    from server.kernel.storage.ports import Storage

OAuthProvider = Literal["google", "feishu"]
DEFAULT_NAME = "主人"
EMAIL_TAKEN = "这个邮箱已用口令注册，请先用口令登录，再在设置里挂上 Google"


@dataclass(frozen=True)
class OAuthStart:
    """发起结果：要跳去的地址、要写进 cookie 的 state、cookie 有效秒数。"""

    location: str
    state: str = field(repr=False)
    max_age: int


@dataclass(frozen=True)
class OAuthDone:
    """回调结果：登录时有 ``signed_in``；挂上时 ``linked`` 为真；``return_to`` 已校验过。"""

    signed_in: SignedIn | None
    return_to: str
    linked: bool


@dataclass(frozen=True)
class _Who:
    """第三方认出的人：``email`` 只在来源保证已验证时才有值。"""

    subject: str
    email: str | None
    name: str | None


def safe_return_to(raw: str | None) -> str:
    """只收站内路径：以单个 ``/`` 开头、第二个字符不是 ``/`` 或 ``\\``、没有控制字符，否则 ``/``。"""
    if raw is None or not raw.startswith("/") or raw[1:2] in ("/", "\\"):
        return "/"
    if any(ord(c) < 0x20 or ord(c) == 0x7F for c in raw) or "\\" in raw:
        return "/"
    return raw


class OwnerOAuth:
    """Google 与飞书登录的流程（见模块说明）。"""

    def __init__(self, *, accounts: OwnerAccounts,
                 directory: Deferred[OwnerDirectory] | OwnerDirectory,
                 issuer: Deferred[ScopeIssuer] | ScopeIssuer, storage: Deferred[Storage] | Storage,
                 settings: AccountsSettings, google: GoogleClient | None,
                 feishu: FeishuClient | None, feishu_app: tuple[str, str] | None,
                 clock: Callable[[], datetime]) -> None:
        """依赖经构造函数注入；``feishu_app`` 是 ``(app_id, app_secret)``。"""
        self._accounts = accounts
        self._directory = directory
        self._issuer = issuer
        self._storage = storage
        self._google = google
        self._feishu = feishu
        self._feishu_app = feishu_app
        self._clock = clock
        self._public_url = settings.public_url.rstrip("/")

    def _dir(self) -> OwnerDirectory:
        """主人目录。"""
        return resolve(self._directory)

    def _redirect_uri(self, provider: OAuthProvider) -> str:
        """回调地址。"""
        return f"{self._public_url}/v2/auth/oauth/{provider}/callback"

    def _configured(self, provider: OAuthProvider) -> bool:
        """这种登录有没有开通。"""
        if provider == "google":
            return self._google is not None
        return self._feishu is not None and self._feishu_app is not None

    async def start(self, provider: OAuthProvider, *, intent: Literal["login", "link"],
                    return_to: str | None, link_owner_id: OwnerId | None,
                    setup_token: str | None) -> OAuthStart:
        """发起一次登录或挂上，回授权页地址与要写进 cookie 的 state。

        Raises:
            NotFoundError: 这种登录没开通。
            InvalidRequestError: 挂上却没说挂给谁。
        """
        if not self._configured(provider):
            raise NotFoundError("没有开通这种登录")
        if intent == "link" and link_owner_id is None:
            raise InvalidRequestError("挂上登录方式需要先登录")
        state, verifier, nonce = secrets.token_urlsafe(32), new_code_verifier(), \
            secrets.token_urlsafe(32)
        await self._dir().put_attempt(OAuthAttempt(
            state_hash=login_token_hash(state), provider=provider, code_verifier=verifier,
            nonce=nonce, intent=intent, return_to=safe_return_to(return_to),
            expires_at=self._clock() + OAUTH_TTL,
            link_owner_id=link_owner_id if intent == "link" else None,
            setup_token_hash=None if setup_token is None else login_token_hash(setup_token)))
        challenge, redirect = code_challenge(verifier), self._redirect_uri(provider)
        if provider == "google":
            assert self._google is not None
            url = self._google.authorize_url(redirect_uri=redirect, state=state, nonce=nonce,
                                             code_challenge=challenge)
        else:
            assert self._feishu is not None
            assert self._feishu_app is not None
            url = self._feishu.authorize_url(app_id=self._feishu_app[0], redirect_uri=redirect,
                                             state=state, code_challenge=challenge)
        return OAuthStart(url, state, int(OAUTH_TTL.total_seconds()))

    async def callback(self, provider: OAuthProvider, *, state: str | None,
                       cookie_state: str | None, code: str | None) -> OAuthDone:
        """回调：校验 state，换身份，再登录、注册或挂上（见模块说明）。

        Raises:
            OAuthRejected: state 缺、与 cookie 不符、尝试无效，或第三方拒绝。
            RuntimeUnavailableError: 第三方暂时不可用。
        """
        if not state or not cookie_state \
                or not hmac.compare_digest(state.encode(), cookie_state.encode()):
            raise OAuthRejected("登录请求无效，请重新开始")
        attempt = await self._dir().take_attempt(login_token_hash(state), self._clock())
        if attempt is None or attempt.provider != provider or not code:
            raise OAuthRejected("登录请求无效，请重新开始")
        who = await self._identify(provider, attempt, code)
        if attempt.intent == "link":
            return await self._link(provider, attempt, who)
        return await self._login(provider, attempt, who)

    async def _identify(self, provider: OAuthProvider, attempt: OAuthAttempt,
                        code: str) -> _Who:
        """用授权码换出身份。"""
        redirect = self._redirect_uri(provider)
        if provider == "google":
            if self._google is None:
                raise NotFoundError("没有开通这种登录")
            g = await self._google.exchange(code=code, redirect_uri=redirect,
                                            code_verifier=attempt.code_verifier,
                                            nonce=attempt.nonce)
            email = g.email.strip().lower() if g.email and g.email_verified else None
            return _Who(g.subject, email, g.name)
        if self._feishu is None or self._feishu_app is None:
            raise NotFoundError("没有开通这种登录")
        try:
            token = await self._feishu.exchange_code(
                app_id=self._feishu_app[0], app_secret=self._feishu_app[1], code=code,
                redirect_uri=redirect, code_verifier=attempt.code_verifier)
            info = await self._feishu.user_info(token)
        except FeishuError as e:
            if e.kind == "unavailable":
                raise RuntimeUnavailableError("飞书暂时不可用") from e
            raise OAuthRejected("飞书没有放行这次登录") from e
        return _Who(info.union_id, None, info.name)

    def _method(self, provider: OAuthProvider, who: _Who, owner_id: OwnerId) -> LoginMethod:
        """这位身份对应的登录方式（已验证）。"""
        now = self._clock()
        return LoginMethod(owner_id=owner_id, kind=provider, subject=who.subject,
                           verified_at=now, created_at=now, email=who.email)

    async def _link(self, provider: OAuthProvider, attempt: OAuthAttempt,
                    who: _Who) -> OAuthDone:
        """挂到当前主人。"""
        owner_id = attempt.link_owner_id
        if owner_id is None:
            raise OAuthRejected("登录请求无效，请重新开始")
        owner = await self._dir().get_owner(owner_id)
        if owner is None or owner.status != "active":
            # 发起之后主人进了注销（或被删）：不再往他名下挂登录方式
            raise OAuthRejected("账号不可用，请重新登录")
        existing = await self._dir().find_login(provider, who.subject)
        if existing is not None:
            if existing.owner_id != owner_id:
                raise LoginTaken("这个登录方式已属于别的账号")
            return OAuthDone(None, attempt.return_to, linked=True)
        await self._dir().add_login(self._method(provider, who, owner_id))
        scope = await resolve(self._issuer).owner(owner_id)
        async with resolve(self._storage).unit_of_work(scope) as uow:
            uow.events.append("owner.LoginMethodLinked", {"kind": provider}, label=OWNER_LABEL)
        return OAuthDone(None, attempt.return_to, linked=True)

    async def _login(self, provider: OAuthProvider, attempt: OAuthAttempt,
                     who: _Who) -> OAuthDone:
        """登录；没有这位身份就按策略注册。"""
        existing = await self._dir().find_login(provider, who.subject)
        if existing is not None:
            signed = await self._accounts.start_session(existing.owner_id, client="web")
            return OAuthDone(signed, attempt.return_to, linked=False)
        if who.email is not None \
                and await self._dir().find_login("password", who.email) is not None:
            raise ConflictError(EMAIL_TAKEN)
        used = await self._accounts.admit_signup(token_hash=attempt.setup_token_hash,
                                                 email=who.email)
        signed = await self._register(provider, who, used)
        return OAuthDone(signed, attempt.return_to, linked=False)

    async def _register(self, provider: OAuthProvider, who: _Who,
                        used: OneTimeToken | None) -> SignedIn:
        """建主人并开会话；建失败把兑现掉的令牌放回去。"""
        try:
            owner_id = await self._accounts.register(
                login=self._method(provider, who, PLACEHOLDER_OWNER), display_name=who.name or DEFAULT_NAME,
                email=who.email, locale=DEFAULT_LOCALE, timezone=DEFAULT_TIMEZONE,
                method=provider)
        except BaseException:
            if used is not None:
                await self._dir().put_token(used)
            raise
        signed = await self._accounts.start_session(owner_id, client="web")
        return replace(signed, created=True)


__all__ = ["OAuthDone", "OAuthProvider", "OAuthStart", "OwnerOAuth", "safe_return_to"]
