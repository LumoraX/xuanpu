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

import logging
from dataclasses import dataclass, field, replace
from datetime import timedelta
from typing import TYPE_CHECKING, Any, Literal

import anyio

from server.kernel.errors import (
    AuthenticationError,
    ConflictError,
    InvalidRequestError,
    NotFoundError,
    PermissionDeniedError,
)
from server.kernel.notify.email import TransactionalMailError
from server.kernel.owner.account_mail import already_registered_mail, reset_mail, verify_mail
from server.kernel.owner.deferred import Deferred, resolve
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
    PROFILE_COLLECTION,
    PROFILE_ID,
    Preferences,
    ProfileStore,
    validate_locale,
    validate_timezone,
)
from server.kernel.owner.ratelimit import SignupThrottled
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
_log = logging.getLogger(__name__)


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


class OwnerAccounts:
    """主人的账号服务（见模块说明）。"""

    def __init__(self, *, directory: Deferred[OwnerDirectory] | OwnerDirectory,
                 storage: Deferred[Storage] | Storage,
                 control: Deferred[ControlPlaneStore] | ControlPlaneStore,
                 identity: Deferred[IdentityStore] | IdentityStore,
                 mail: Deferred[TransactionalMail] | TransactionalMail,
                 issuer: Deferred[ScopeIssuer] | ScopeIssuer,
                 hashing: PasswordHashing, settings: AccountsSettings,
                 clock: Callable[[], datetime], signup_limit: SlidingWindowLimit,
                 forgot_ip_limit: SlidingWindowLimit,
                 forgot_email_limit: SlidingWindowLimit) -> None:
        """依赖都经构造函数注入；带 ``Deferred`` 的在用到时才取。"""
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
        self._forgot_ip_limit = forgot_ip_limit
        self._forgot_email_limit = forgot_email_limit
        self._profiles = ProfileStore(storage)
        self._public_url = settings.public_url.rstrip("/")

    def _dir(self) -> OwnerDirectory:
        """主人目录。"""
        return resolve(self._directory)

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
        """兑现设置或邀请令牌，直接建主人并登录；注册没成（任何错、含取消）就把令牌放回去再抛。"""
        t = await self._redeem_signup_token(raw, form.email)
        try:
            owner_id = await self._register_password(form)
        except BaseException:
            # 令牌没用掉（邮箱被占、目录挂了、被取消……）：放回去，修好或换个邮箱还能用
            await self._restore_token(t)
            raise
        return await self._open_session(owner_id, "web", created=True)

    async def _restore_token(self, t: OneTimeToken) -> None:
        """把兑现掉却没用上的令牌放回去。

        屏蔽取消，免得被取消时令牌丢了；放回失败只记日志（不带令牌），由调用方抛原来的错。
        """
        with anyio.CancelScope(shield=True):
            try:
                await self._dir().put_token(t)
            except Exception:
                _log.exception("放回开通令牌失败：令牌用途 %s", t.purpose)

    async def _redeem_signup_token(self, raw: str, email: str) -> OneTimeToken:
        """按令牌原文兑现开通令牌。"""
        return await self._redeem_signup_hash(login_token_hash(raw), email)

    async def admit_signup(self, *, token_hash: str | None,
                           email: str | None) -> OneTimeToken | None:
        """OAuth 新身份注册前的准入：与口令注册同一套策略。

        给了令牌摘要就兑现（规则同 ``signup``）并回令牌，调用方注册失败时可放回；没给令牌只有
        ``signup=open`` 放行（回 None）。

        Raises:
            SignupClosed: 策略不收又没带令牌。
            InvalidRequestError: 令牌兑现不了，或带邮箱的邀请与 ``email`` 不符。
        """
        if token_hash is not None:
            return await self._redeem_signup_hash(token_hash, email)
        if self._settings.signup != "open":
            raise SignupClosed("现在不开放注册，需要邀请链接")
        return None

    async def _redeem_signup_hash(self, token_hash: str, email: str | None) -> OneTimeToken:
        """先按 ``setup``、再按 ``invite`` 兑现；带邮箱的邀请必须同邮箱（不同则放回去再拒）。"""
        now, d = self._clock(), self._dir()
        t = await d.take_token(token_hash, "setup", now) \
            or await d.take_token(token_hash, "invite", now)
        if t is None:
            raise InvalidRequestError(LINK_INVALID)
        if t.purpose == "setup" and await d.has_owner():
            # 设置令牌只用来开通首位主人；已有主人后作废
            raise InvalidRequestError(LINK_INVALID)
        if t.purpose == "invite" and t.email is not None and t.email != email:
            await d.put_token(t)
            raise InvalidRequestError("这条邀请不是给这个邮箱的")
        return t

    async def _send_verification(self, form: _Pending) -> None:
        """存验证令牌并发确认信。

        不删这个邮箱先前的验证令牌：否则别人随后用同一邮箱再注册，就能作废真主人还没点的链接。
        """
        payload = {"password_hash": form.password_hash, "display_name": form.display_name,
                   "locale": form.locale, "timezone": form.timezone}
        token = await self.issue_token("verify_email", email=form.email, ttl=VERIFY_TTL,
                                       payload=payload)
        subject, body = verify_mail(self.link("verify-email", token))
        await resolve(self._mail).send(form.email, subject, body, purpose="verify_email")

    async def verify_email(self, token: str) -> SignedIn:
        """兑现验证链接：按待注册资料建主人并登录。

        Raises:
            InvalidRequestError: 链接无效、过期或已用过。
            SignupClosed: 发信之后注册策略改成了不收（令牌已作废，不建主人）。
            LoginTaken: 这个邮箱在此期间已被别的注册占了。
        """
        t = await self._dir().take_token(login_token_hash(token), "verify_email", self._clock())
        if t is None or t.email is None:
            raise InvalidRequestError(LINK_INVALID)
        if self._settings.signup != "open":
            # 兑现时再核一次策略：令牌已吃掉、不放回，策略收紧后旧链接不再能建主人
            raise SignupClosed("现在不开放注册，需要邀请链接")
        p = t.payload
        try:
            form = _Pending(t.email, p["password_hash"], p["display_name"], p["locale"],
                            p["timezone"])
        except KeyError as e:
            raise InvalidRequestError(LINK_INVALID) from e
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
        await create_shadow_tenant(resolve(self._control), owner_id, now=now)
        first = None if login is None else replace(login, owner_id=owner_id)
        try:
            await self._dir().create_owner(Owner(owner_id, "active", now), first)
        except BaseException:
            # 目录没写成（含被取消）：删掉刚建的影子租户，原错照抛
            await self._compensate(owner_id, drop_owner=False)
            raise
        profile = OwnerProfile(owner_id=owner_id, display_name=display_name, email=email,
                               locale=locale, timezone=timezone)
        try:
            await self._write_profile(profile, method)
        except BaseException:
            # 资料没写成（含被取消）：删主人与影子租户，不留半个主人
            await self._compensate(owner_id, drop_owner=True)
            raise
        return owner_id

    async def discard_owner(self, owner_id: OwnerId) -> None:
        """丢弃一位刚建成的主人（资料文档、目录行、影子租户），供迁移在后续步骤失败时收尾。

        屏蔽取消；任何一步失败只记日志，不抛（调用方正在抛原来的错）。
        """
        with anyio.CancelScope(shield=True):
            try:
                scope = await resolve(self._issuer).owner(owner_id)
                storage = resolve(self._storage)
                doc = await storage.documents.get(scope, PROFILE_COLLECTION, PROFILE_ID)
                if doc is not None:
                    async with storage.unit_of_work(scope) as uow:
                        await uow.documents.delete(scope, PROFILE_COLLECTION, PROFILE_ID,
                                                   expected_version=doc.version)
            except Exception:
                _log.exception("丢弃主人时删资料文档失败：主人 %s", owner_id)
            await self._compensate(owner_id, drop_owner=True)

    async def _compensate(self, owner_id: OwnerId, *, drop_owner: bool) -> None:
        """注册补偿：（按需删主人，）再按三步删影子租户。

        屏蔽取消，免得补偿做到一半被打断；补偿本身失败只记日志，由调用方抛原来的错，不让补偿的错
        盖住真正的原因。
        """
        with anyio.CancelScope(shield=True):
            try:
                if drop_owner:
                    await self._dir().delete_owner(owner_id)
                await erase_shadow_tenant(resolve(self._control), resolve(self._identity), owner_id)
            except Exception:
                _log.exception("注册补偿失败：主人 %s 可能残留目录行或影子租户", owner_id)

    async def _write_profile(self, profile: OwnerProfile, method: LoginKind | None) -> None:
        """经签发器取主人作用域，一个事务里写资料文档并追加 ``owner.Registered``。"""
        scope = await resolve(self._issuer).owner(profile.owner_id)
        async with resolve(self._storage).unit_of_work(scope) as uow:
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
        try:
            await self._check_password(m, password)
        except NotFoundError:
            # 查到之后、记失败或清计数之前，这一行被注销工作者删了：主人已不在，照无此人答，
            # 不把「登录方式不存在」的 404 漏给对方（登录失败一律同一句 401）
            raise AuthenticationError(REJECTED) from None
        owner = await d.get_owner(m.owner_id)
        if owner is None or owner.status != "active" or m.verified_at is None:
            raise AuthenticationError(REJECTED)
        return await self._open_session(m.owner_id, client, created=False)

    async def _check_password(self, m: LoginMethod, password: str) -> None:
        """核对口令（锁定期内不核对）；错了原子地计一次失败并抛 401。

        对了清计数与锁定；参数过时就按新参数重算，只在库里仍是刚核对的那份摘要时写回（期间被
        重置或改过就不写，不拿旧口令盖掉新口令）。
        """
        d, now = self._dir(), self._clock()
        if m.locked_until is not None and m.locked_until > now:
            await self._hashing.verify_absent(password)  # 耗时与无此人相近，不借时间差暴露锁定
            raise AuthenticationError(REJECTED)
        if m.password_hash is None:
            await self._hashing.verify_absent(password)
            raise AuthenticationError(REJECTED)
        ok, rehashed = await self._hashing.verify(m.password_hash, password)
        if not ok:
            await d.record_login_failure(m.kind, m.subject, now=now,
                                         threshold=LOCK_AFTER_FAILURES, lock_for=_LOCK)
            raise AuthenticationError(REJECTED)
        await d.reset_login_failures(m.kind, m.subject)
        if rehashed is not None:
            await d.replace_password_hash(m.kind, m.subject, new_hash=rehashed,
                                          expected_old=m.password_hash)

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

    async def forgot_password(self, email: str, *, client_ip: str) -> None:
        """认识的邮箱发重置信；不认识的什么都不做、照常返回（不透露）。

        每 IP 每小时 10 次、每邮箱每小时 3 次；超了静默什么都不做（接口照常回 202，不让人探测），
        只记一条不带邮箱的 INFO 日志；邮箱格式不对同样静默返回。重置信发不出去（``TransactionalMailError``）也照常返回，
        只记一条不带邮箱的 WARNING 日志。
        """
        try:
            addr = normalize_email(email)
        except InvalidRequestError:
            # 邮箱形状不对也照常返回：接口对任何输入都回 202，不让人借错误探测
            _log.info("找回口令请求的邮箱格式不对，已忽略（client_ip=%s）", client_ip)
            return
        try:
            self._forgot_ip_limit.hit(client_ip)
            self._forgot_email_limit.hit(addr)
        except SignupThrottled:
            _log.info("找回口令请求太频繁，已忽略（client_ip=%s）", client_ip)
            return
        m = await self._dir().find_login("password", addr)
        if m is None:
            return
        try:
            await self._send_reset(m, notice=False)
        except TransactionalMailError as exc:
            # 只认发信失败（没配发信、SMTP 连不上、存的地址发不了）：记日志、照常返回，否则「认识的
            # 邮箱 503、不认识的 202」就成了探测账号的口子。存储等别的错误照常上抛。
            _log.warning("找回口令的重置信没发出去（%s，client_ip=%s）", exc.code, client_ip)

    async def reset_token(self, m: LoginMethod) -> str:
        """给这个口令登录方式签一张重置令牌；同一主人旧的重置令牌先删。"""
        await self._dir().delete_tokens(owner_id=m.owner_id, purpose="reset_password")
        return await self.issue_token("reset_password", email=m.subject, owner_id=m.owner_id,
                                      ttl=RESET_TTL)

    async def _send_reset(self, m: LoginMethod, *, notice: bool) -> None:
        """发重置信；``notice`` 为真时是「你已有账号」那封。

        「你已有账号」那封是别人拿这个邮箱注册触发的，只多签一张令牌、不删已有的：否则谁都能用
        注册接口作废主人手里还没用的重置链接。主人自己点「忘记口令」才只认最新一条。
        """
        if notice:
            token = await self.issue_token("reset_password", email=m.subject,
                                           owner_id=m.owner_id, ttl=RESET_TTL)
        else:
            token = await self.reset_token(m)
        link = self.link("reset-password", token)
        subject, body = already_registered_mail(link) if notice else reset_mail(link)
        await resolve(self._mail).send(m.subject, subject, body, purpose="reset_password")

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
        if not await d.replace_password_hash(m.kind, m.subject, new_hash=new_hash,
                                             expected_old=None):
            raise InvalidRequestError(LINK_INVALID)
        await d.reset_login_failures(m.kind, m.subject)
        if m.verified_at is None:
            # 能收到重置信就证明邮箱是他的
            await d.update_login(replace(m, verified_at=now))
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
        m = found[0]
        validate_new_password(new, username=m.subject)
        await self._check_password(m, current)
        if not await self._dir().replace_password_hash(
                m.kind, m.subject, new_hash=await self._hashing.hash(new), expected_old=None):
            raise NotFoundError("没有这个登录方式")
        await self._dir().delete_sessions(owner_id, keep=keep_hash)

    # --- 登录方式与令牌 ---

    async def remove_login_method(self, owner_id: OwnerId, kind: LoginKind,
                                  subject: str) -> None:
        """摘掉一种登录方式。

        Raises:
            NotFoundError: 不是这位主人的登录方式。
            ConflictError: 只剩这一种。
            InvalidRequestError: 口令方式的标识不像邮箱。
        """
        if kind == "password":
            subject = normalize_email(subject)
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
