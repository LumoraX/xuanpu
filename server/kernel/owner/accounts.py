"""主人的账号服务：邮箱注册与验证、登录与锁定、会话、找回与改口令、登录方式、开通令牌。

::

    signup        → 限速、规整邮箱、校验口令与时区语言；
                    带设置或邀请令牌：直接建主人并登录（登录方式记为已验证）；
                    没有令牌：只有 ``signup=open`` 收，存 ``verify_email`` 令牌（待注册资料在
                    payload 里）并发信；邮箱已被占用改发一封「你已有账号」的找回信，对外不区分
    verify_email  → 兑现验证令牌才真正建主人（没人能抢注别人的邮箱，也不留半个主人）并登录
    login         → 统一 401「邮箱或口令不正确」；无此人也算一次摘要；连错 5 次锁 15 分钟
    forgot/reset  → 找回不透露邮箱是否存在；重置后清锁定、作废该主人全部会话
    change        → 核对旧口令（错了计入失败次数），留下当前会话、作废其余

**注册的顺序与补偿**（``register``，OAuth 与旧数据迁移也复用）：影子租户 → 目录（主人与首个
登录方式同一事务）→ 经 ``ScopeIssuer.owner`` 签出作用域，在一个 ``UnitOfWork`` 里写资料文档并追加
``owner.Registered``。目录写失败删影子租户再抛；资料写失败删主人与影子租户再抛。

**令牌与会话**：一次性令牌与会话令牌都是 32 字节随机数，库里只存 SHA-256 摘要；会话有效期固定
（不滑动），每次 ``authenticate`` 都查库，``last_seen_at`` 超过节流间隔才写。令牌、口令与口令摘要
不进异常文案、日志与 repr。
"""

from __future__ import annotations

from dataclasses import dataclass, field, replace
from datetime import timedelta
from typing import TYPE_CHECKING, Any, Literal, cast

from server.composition._parts import Lazy
from server.kernel.errors import (
    AuthenticationError,
    ConflictError,
    InvalidRequestError,
    NotFoundError,
    PermissionDeniedError,
)
from server.kernel.owner.account_mail import already_registered_mail, reset_mail, verify_mail
from server.kernel.owner.directory import LoginTaken
from server.kernel.owner.domain import (
    RESET_TTL,
    TOUCH_INTERVAL,
    VERIFY_TTL,
    AuthSession,
    LoginMethod,
    OneTimeToken,
    Owner,
    normalize_email,
)
from server.kernel.owner.identity.accounts import LOCK_AFTER_FAILURES, LOCK_SECONDS
from server.kernel.owner.identity.cookies import login_token_hash, new_login_token
from server.kernel.owner.identity.passwords import validate_new_password
from server.kernel.owner.ports import OwnerProfile
from server.kernel.owner.profiles import (
    DEFAULT_LOCALE,
    DEFAULT_TIMEZONE,
    Preferences,
    ProfileStore,
    validate_locale,
    validate_timezone,
)
from server.kernel.owner.shadow_tenant import create_shadow_tenant, erase_shadow_tenant
from server.kernel.scope import OWNER_LABEL, OwnerId, new_owner_id

if TYPE_CHECKING:
    from collections.abc import Callable, Mapping
    from datetime import datetime

    from server.kernel.notify.ports import TransactionalMail
    from server.kernel.owner.directory import OwnerDirectory
    from server.kernel.owner.domain import ClientKind, LoginKind, TokenPurpose
    from server.kernel.owner.identity.passwords import PasswordHashing
    from server.kernel.owner.identity.store import IdentityStore
    from server.kernel.owner.ratelimit import SlidingWindowLimit
    from server.kernel.scope import ScopeIssuer
    from server.kernel.storage.controlplane.store import ControlPlaneStore
    from server.kernel.storage.ports import Storage

REJECTED = "邮箱或口令不正确"
"""登录失败的统一文案：不透露是无此人、口令错、锁定还是停用。"""
LINK_INVALID = "链接无效或已过期"
"""一次性链接兑现不了的统一文案。"""
DEFAULT_DISPLAY_NAME = "主人"
"""没给名字时怎么称呼。"""
PLACEHOLDER_OWNER = OwnerId("own_pending")
"""注册前登录方式里的占位主人 id，``register`` 会换成新 id。"""
_LOCK = timedelta(seconds=LOCK_SECONDS)


class SignupClosed(PermissionDeniedError):
    """注册策略不收（``invite`` 或 ``closed`` 又没带有效令牌）。"""

    code = "signup_closed"


@dataclass(frozen=True)
class SignedIn:
    """登录结果：会话令牌（只交给 cookie）、cookie 有效秒数、是否新建了主人。"""

    owner_id: OwnerId
    token: str = field(repr=False)
    max_age: int
    created: bool


@dataclass(frozen=True)
class AccountsSettings:
    """账号服务的配置。

    Attributes:
        public_url: 对外地址，一次性链接以它开头（末尾的 ``/`` 会去掉）。
        signup: 注册策略。
        session_ttl: 会话有效期（不滑动）。
    """

    public_url: str
    signup: Literal["open", "invite", "closed"]
    session_ttl: timedelta


@dataclass(frozen=True)
class _Pending:
    """校验过的注册资料（口令已算成摘要）。"""

    email: str
    password_hash: str = field(repr=False)
    display_name: str
    locale: str
    timezone: str


def _get[T](dep: Lazy[T] | T) -> T:
    """取依赖：组合根的 ``Lazy`` 就现取，否则原样。"""
    if isinstance(dep, Lazy):
        return cast("T", dep.get())
    return dep


class OwnerAccounts:
    """主人的账号服务（见模块说明）。"""

    def __init__(self, *, directory: Lazy[OwnerDirectory] | OwnerDirectory,
                 storage: Lazy[Storage] | Storage,
                 control: Lazy[ControlPlaneStore] | ControlPlaneStore,
                 identity: Lazy[IdentityStore] | IdentityStore,
                 mail: Lazy[TransactionalMail] | TransactionalMail,
                 issuer: Lazy[ScopeIssuer] | ScopeIssuer,
                 hashing: PasswordHashing, settings: AccountsSettings,
                 clock: Callable[[], datetime], signup_limit: SlidingWindowLimit) -> None:
        """依赖都经构造函数注入；带 ``Lazy`` 的在用到时才取。"""
        self._directory = directory
        self._storage = storage
        self._control = control
        self._identity = identity
        self._mail = mail
        self._issuer = issuer
        self._hashing = hashing
        self._settings = settings
        self._clock = clock
        self._signup_limit = signup_limit
        self._profiles = ProfileStore(storage)
        self._public_url = settings.public_url.rstrip("/")

    def _dir(self) -> OwnerDirectory:
        """主人目录。"""
        return _get(self._directory)

    def link(self, path: str, token: str) -> str:
        """一次性链接：``{public_url}/{path}#token={token}``。"""
        return f"{self._public_url}/{path}#token={token}"

    # --- 注册 ---

    async def signup(self, *, email: str, password: str, display_name: str | None = None,
                     locale: str | None = None, timezone: str | None = None,
                     setup_token: str | None = None, client_ip: str) -> SignedIn | None:
        """注册。带有效令牌直接登录并回 ``SignedIn``；否则发信并回 None（见模块说明）。

        Raises:
            SignupThrottled: 同一 IP 注册太频繁。
            InvalidRequestError: 邮箱、口令、语言或时区不合规则，或令牌兑现不了。
            SignupClosed: 注册策略不收又没带令牌。
        """
        self._signup_limit.hit(client_ip)
        form = await self._signup_form(email, password, display_name, locale, timezone)
        if setup_token is not None:
            return await self._signup_with_token(setup_token, form)
        if self._settings.signup != "open":
            raise SignupClosed("现在不开放注册，需要邀请链接")
        existing = await self._dir().find_login("password", form.email)
        if existing is not None:
            # 对外与新注册一样回 None；发到邮箱里的是找回信，只有邮箱主人看得到
            await self._send_reset(existing, notice=True)
            return None
        await self._send_verification(form)
        return None

    async def _signup_form(self, email: str, password: str, display_name: str | None,
                           locale: str | None, timezone: str | None) -> _Pending:
        """规整与校验注册资料，算口令摘要（邮箱占没占都算，免得凭耗时探测）。"""
        addr = normalize_email(email)
        validate_new_password(password, username=addr)
        loc = validate_locale(locale) if locale is not None else DEFAULT_LOCALE
        tz = validate_timezone(timezone) if timezone is not None else DEFAULT_TIMEZONE
        name = (display_name or "").strip() or DEFAULT_DISPLAY_NAME
        return _Pending(addr, await self._hashing.hash(password), name, loc, tz)

    async def _signup_with_token(self, raw: str, form: _Pending) -> SignedIn:
        """兑现设置或邀请令牌，直接建主人并登录；邮箱已被占用时令牌放回去再抛。"""
        t = await self._redeem_signup_token(raw, form.email)
        try:
            owner_id = await self._register_password(form)
        except LoginTaken:
            # 令牌没用掉：放回去，换个邮箱还能用
            await self._dir().put_token(t)
            raise
        return await self._open_session(owner_id, "web", created=True)

    async def _redeem_signup_token(self, raw: str, email: str) -> OneTimeToken:
        """先按 ``setup``、再按 ``invite`` 兑现；带邮箱的邀请必须同邮箱（不同则放回去再拒）。"""
        token_hash, now, d = login_token_hash(raw), self._clock(), self._dir()
        t = await d.take_token(token_hash, "setup", now) \
            or await d.take_token(token_hash, "invite", now)
        if t is None:
            raise InvalidRequestError(LINK_INVALID)
        if t.purpose == "invite" and t.email is not None and t.email != email:
            await d.put_token(t)
            raise InvalidRequestError("这条邀请不是给这个邮箱的")
        return t

    async def _send_verification(self, form: _Pending) -> None:
        """存验证令牌（只认这个邮箱最新的一条）并发确认信。"""
        await self._dir().delete_tokens(email=form.email, purpose="verify_email")
        payload = {"password_hash": form.password_hash, "display_name": form.display_name,
                   "locale": form.locale, "timezone": form.timezone}
        token = await self.issue_token("verify_email", email=form.email, ttl=VERIFY_TTL,
                                       payload=payload)
        subject, body = verify_mail(self.link("verify-email", token))
        await _get(self._mail).send(form.email, subject, body, purpose="verify_email")

    async def verify_email(self, token: str) -> SignedIn:
        """兑现验证链接：按待注册资料建主人并登录。

        Raises:
            InvalidRequestError: 链接无效、过期或已用过。
            LoginTaken: 这个邮箱在此期间已被别的注册占了。
        """
        t = await self._dir().take_token(login_token_hash(token), "verify_email", self._clock())
        if t is None or t.email is None:
            raise InvalidRequestError(LINK_INVALID)
        p = t.payload
        form = _Pending(t.email, p["password_hash"], p["display_name"], p["locale"],
                        p["timezone"])
        owner_id = await self._register_password(form)
        return await self._open_session(owner_id, "web", created=True)

    async def _register_password(self, form: _Pending) -> OwnerId:
        """以已验证的口令登录方式注册。"""
        now = self._clock()
        login = LoginMethod(owner_id=PLACEHOLDER_OWNER, kind="password", subject=form.email,
                            verified_at=now, created_at=now, password_hash=form.password_hash,
                            email=form.email)
        return await self.register(login=login, display_name=form.display_name,
                                   email=form.email, locale=form.locale,
                                   timezone=form.timezone, method="password")

    async def register(self, *, login: LoginMethod | None, display_name: str,
                       email: str | None, locale: str, timezone: str,
                       method: LoginKind | None) -> OwnerId:
        """建一位主人（顺序与补偿见模块说明）；``login.owner_id`` 由本函数换成新 id。

        ``method`` 为 None（旧数据迁来的）时不追加 ``owner.Registered``。

        Raises:
            LoginTaken: 登录方式已被别的主人占用（影子租户已删掉）。
        """
        owner_id, now = new_owner_id(), self._clock()
        control, identity = _get(self._control), _get(self._identity)
        await create_shadow_tenant(control, owner_id, now=now)
        first = None if login is None else replace(login, owner_id=owner_id)
        try:
            await self._dir().create_owner(Owner(owner_id, "active", now), first)
        except Exception:
            # 目录没写成：删掉刚建的影子租户，原错照抛
            await erase_shadow_tenant(control, identity, owner_id)
            raise
        profile = OwnerProfile(owner_id=owner_id, display_name=display_name, email=email,
                               locale=locale, timezone=timezone)
        try:
            await self._write_profile(profile, method)
        except Exception:
            # 资料没写成：删主人与影子租户，不留半个主人
            await self._dir().delete_owner(owner_id)
            await erase_shadow_tenant(control, identity, owner_id)
            raise
        return owner_id

    async def _write_profile(self, profile: OwnerProfile, method: LoginKind | None) -> None:
        """经签发器取主人作用域，一个事务里写资料文档并追加 ``owner.Registered``。"""
        scope = await _get(self._issuer).owner(profile.owner_id)
        async with _get(self._storage).unit_of_work(scope) as uow:
            await self._profiles.create(uow, scope, profile, Preferences())
            if method is not None:
                uow.events.append("owner.Registered", {"method": method}, label=OWNER_LABEL)

    # --- 登录与会话 ---

    async def login(self, email: str, password: str, *,
                    client: ClientKind = "web") -> SignedIn:
        """邮箱口令登录。任何一步不过都抛同一个 ``AuthenticationError(REJECTED)``。

        Raises:
            InvalidRequestError: 邮箱格式不对（与是否注册无关，不透露存在与否）。
        """
        d = self._dir()
        m = await d.find_login("password", normalize_email(email))
        if m is None or m.password_hash is None:
            await self._hashing.verify_absent(password)
            raise AuthenticationError(REJECTED)
        await self._check_password(m, password)
        owner = await d.get_owner(m.owner_id)
        if owner is None or owner.status != "active" or m.verified_at is None:
            raise AuthenticationError(REJECTED)
        return await self._open_session(m.owner_id, client, created=False)

    async def _check_password(self, m: LoginMethod, password: str) -> LoginMethod:
        """核对口令（锁定期内不核对）；错了计入失败并抛 401，对了清计数、按需写回新摘要。"""
        now = self._clock()
        if m.locked_until is not None and m.locked_until > now:
            raise AuthenticationError(REJECTED)
        if m.password_hash is None:
            await self._hashing.verify_absent(password)
            raise AuthenticationError(REJECTED)
        ok, rehashed = await self._hashing.verify(m.password_hash, password)
        if not ok:
            await self._record_failure(m, now)
            raise AuthenticationError(REJECTED)
        if m.failed_count or m.locked_until is not None or rehashed is not None:
            m = replace(m, failed_count=0, locked_until=None,
                        password_hash=rehashed or m.password_hash)
            await self._dir().update_login(m)
        return m

    async def _record_failure(self, m: LoginMethod, now: datetime) -> None:
        """失败次数加一；到阈值锁定并清零计数。"""
        failures = m.failed_count + 1
        if failures >= LOCK_AFTER_FAILURES:
            updated = replace(m, failed_count=0, locked_until=now + _LOCK)
        else:
            updated = replace(m, failed_count=failures)
        await self._dir().update_login(updated)

    async def start_session(self, owner_id: OwnerId, *, client: ClientKind) -> SignedIn:
        """给已认出的主人开一条新会话（OAuth、桌面接力、旧会话复用）。

        Raises:
            AuthenticationError: 主人不存在或不是 ``active``。
        """
        owner = await self._dir().get_owner(owner_id)
        if owner is None or owner.status != "active":
            raise AuthenticationError("账号不可用")
        return await self._open_session(owner_id, client, created=False)

    async def _open_session(self, owner_id: OwnerId, client: ClientKind, *,
                            created: bool) -> SignedIn:
        """建会话：库里只存令牌摘要，有效期固定。"""
        now, ttl = self._clock(), self._settings.session_ttl
        token, token_hash = new_login_token()
        await self._dir().create_session(AuthSession(
            token_hash=token_hash, owner_id=owner_id, client=client, created_at=now,
            expires_at=now + ttl, last_seen_at=now))
        return SignedIn(owner_id, token, int(ttl.total_seconds()), created)

    async def authenticate(self, token: str) -> tuple[AuthSession, Owner] | None:
        """认会话：只回 ``active`` 主人的未过期会话；``last_seen_at`` 超过节流间隔才写。"""
        now = self._clock()
        found = await self._dir().session(login_token_hash(token), now)
        if found is None:
            return None
        s, owner = found
        if owner.status != "active":
            return None
        if now - s.last_seen_at >= TOUCH_INTERVAL:
            # 写的时候会话已被并发删掉（注销、改口令）就当认不出，不让旧 cookie 复活
            if not await self._dir().touch_session(s.token_hash, now):
                return None
            s = replace(s, last_seen_at=now)
        return s, owner

    async def logout(self, token: str) -> None:
        """删掉这条会话（不存在也算成功）。"""
        await self._dir().delete_session(login_token_hash(token))

    async def sign_out_others(self, owner_id: OwnerId, keep_hash: str) -> int:
        """删主人除 ``keep_hash`` 之外的会话，回删了几条。"""
        return await self._dir().delete_sessions(owner_id, keep=keep_hash)

    # --- 找回与改口令 ---

    async def forgot_password(self, email: str) -> None:
        """认识的邮箱发重置信；不认识的什么都不做、照常返回（不透露）。"""
        m = await self._dir().find_login("password", normalize_email(email))
        if m is not None:
            await self._send_reset(m, notice=False)

    async def reset_token(self, m: LoginMethod) -> str:
        """给这个口令登录方式签一张重置令牌；同一主人旧的重置令牌先删。"""
        await self._dir().delete_tokens(owner_id=m.owner_id, purpose="reset_password")
        return await self.issue_token("reset_password", email=m.subject, owner_id=m.owner_id,
                                      ttl=RESET_TTL)

    async def _send_reset(self, m: LoginMethod, *, notice: bool) -> None:
        """发重置信；``notice`` 为真时是「你已有账号」那封。"""
        link = self.link("reset-password", await self.reset_token(m))
        subject, body = already_registered_mail(link) if notice else reset_mail(link)
        await _get(self._mail).send(m.subject, subject, body, purpose="reset_password")

    async def reset_password(self, token: str, password: str) -> None:
        """兑现重置链接：写新摘要、清锁定、标邮箱已验证、删该主人全部会话。

        Raises:
            InvalidRequestError: 链接兑现不了，或新口令不合规则（此时链接放回去，改了还能用）。
        """
        d, now = self._dir(), self._clock()
        t = await d.take_token(login_token_hash(token), "reset_password", now)
        if t is None or t.owner_id is None or t.email is None:
            raise InvalidRequestError(LINK_INVALID)
        m = await d.find_login("password", t.email)
        if m is None or m.owner_id != t.owner_id:
            raise InvalidRequestError(LINK_INVALID)
        try:
            validate_new_password(password, username=m.subject)
        except InvalidRequestError:
            await d.put_token(t)
            raise
        new_hash = await self._hashing.hash(password)
        await d.update_login(replace(m, password_hash=new_hash, failed_count=0,
                                     locked_until=None, verified_at=m.verified_at or now))
        await d.delete_sessions(m.owner_id)

    async def change_password(self, owner_id: OwnerId, current: str, new: str, *,
                              keep_hash: str) -> None:
        """核对旧口令后改口令，删掉 ``keep_hash`` 以外的会话。

        Raises:
            InvalidRequestError: 还没有口令登录方式，或新口令不合规则。
            AuthenticationError: 旧口令不对或在锁定期（计入失败次数）。
        """
        found = [x for x in await self._dir().logins(owner_id) if x.kind == "password"]
        if not found:
            raise InvalidRequestError("这个账号还没有设口令")
        validate_new_password(new, username=found[0].subject)
        m = await self._check_password(found[0], current)
        await self._dir().update_login(replace(m, password_hash=await self._hashing.hash(new)))
        await self._dir().delete_sessions(owner_id, keep=keep_hash)

    # --- 登录方式与令牌 ---

    async def remove_login_method(self, owner_id: OwnerId, kind: LoginKind,
                                  subject: str) -> None:
        """摘掉一种登录方式。

        Raises:
            NotFoundError: 不是这位主人的登录方式。
            ConflictError: 只剩这一种。
        """
        mine = await self._dir().logins(owner_id)
        if not any(x.kind == kind and x.subject == subject for x in mine):
            raise NotFoundError("没有这个登录方式")
        if len(mine) <= 1:
            raise ConflictError("至少要留一种登录方式")
        if not await self._dir().remove_login(owner_id, kind, subject):
            raise NotFoundError("没有这个登录方式")

    async def issue_token(self, purpose: TokenPurpose, *, email: str | None = None,
                          owner_id: OwnerId | None = None, ttl: timedelta,
                          payload: Mapping[str, Any] | None = None) -> str:
        """存一张一次性令牌（库里只存摘要），回令牌原文；``email`` 先规整。"""
        token, token_hash = new_login_token()
        await self._dir().put_token(OneTimeToken(
            token_hash=token_hash, purpose=purpose, expires_at=self._clock() + ttl,
            email=None if email is None else normalize_email(email), owner_id=owner_id,
            payload=dict(payload) if payload is not None else {}))
        return token


__all__ = [
    "DEFAULT_DISPLAY_NAME", "LINK_INVALID", "REJECTED",
    "AccountsSettings", "OwnerAccounts", "SignedIn", "SignupClosed",
]
