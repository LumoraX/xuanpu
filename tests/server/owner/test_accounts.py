"""账号服务：邮箱注册与验证、登录与锁定、会话、找回与改口令、登录方式、注册补偿。"""

from __future__ import annotations

from datetime import timedelta
from typing import TYPE_CHECKING

import anyio
import pytest

from server.kernel.errors import (
    AuthenticationError,
    ConflictError,
    InvalidRequestError,
    NotFoundError,
    PlatformError,
)
from server.kernel.notify.email import EmailNotConfiguredError, SmtpTransactionalMail
from server.kernel.owner import accounts as accounts_module
from server.kernel.owner.accounts import REJECTED, SignupClosed
from server.kernel.owner.directory import LoginTaken
from server.kernel.owner.domain import SETUP_TTL, LoginMethod, Owner
from server.kernel.owner.identity.cookies import login_token_hash
from server.kernel.owner.profiles import ProfileStore
from server.kernel.owner.ratelimit import SignupThrottled
from server.kernel.scope import OwnerId
from tests.contracts.test_mail_l11 import RecordingTransport
from tests.fakes.scope import scope_for
from tests.server.owner.conftest import cheap_hashing, link_token

if TYPE_CHECKING:
    from server.kernel.owner.accounts import OwnerAccounts, SignedIn
    from server.kernel.owner.directory_memory import MemoryOwnerDirectory
    from server.kernel.storage.controlplane import InMemoryControlPlane
    from server.kernel.storage.memory import MemoryStorage
    from tests.fakes.notify import FakeTransactionalMail
    from tests.server.owner.conftest import AccountsFactory, AdjustableClock

EMAIL = "me@example.com"
PW = "correct horse battery"
PW2 = "another long secret"
IP = "10.0.0.1"


async def _registered(acc: OwnerAccounts, mail: FakeTransactionalMail,
                      email: str = EMAIL, password: str = PW) -> SignedIn:
    """走完邮箱注册与验证，回登录结果。"""
    assert await acc.signup(email=email, password=password, client_ip=IP) is None
    return await acc.verify_email(link_token(mail))


async def test_signup_sends_mail_and_verify_logs_in(
        accounts: AccountsFactory, mail: FakeTransactionalMail,
        control: InMemoryControlPlane, storage: MemoryStorage) -> None:
    """注册只发信；兑现验证链接才建主人、影子租户、资料与事件，并直接登录。"""
    acc = accounts()
    assert await acc.signup(email=EMAIL, password=PW, display_name="小明",
                            client_ip=IP) is None
    assert mail.sent[-1].purpose == "verify_email"
    assert mail.sent[-1].to == EMAIL
    assert "/verify-email#token=" in mail.sent[-1].body
    with pytest.raises(AuthenticationError):
        await acc.login(EMAIL, PW)
    done = await acc.verify_email(link_token(mail))
    assert done.created is True
    assert PW not in repr(done) and done.token not in repr(done)
    again = await acc.login(EMAIL, PW)
    assert again.owner_id == done.owner_id and again.created is False
    tenant = await control.get_tenant(done.owner_id)
    assert tenant is not None and tenant.name == "personal"
    scope = scope_for(done.owner_id)
    profile, _, _ = await ProfileStore(storage).read(scope)
    assert profile.email == EMAIL and profile.display_name == "小明"
    registered = await storage.read(scope, types=["owner.Registered"])
    assert [e.payload for e in registered] == [{"method": "password"}]


async def test_verify_link_expires_and_is_single_use(
        accounts: AccountsFactory, mail: FakeTransactionalMail, clock: AdjustableClock) -> None:
    """验证链接 24 小时过期，兑现一次即作废。"""
    acc = accounts()
    await acc.signup(email=EMAIL, password=PW, client_ip=IP)
    stale = link_token(mail)
    clock.advance(timedelta(hours=24))
    with pytest.raises(InvalidRequestError):
        await acc.verify_email(stale)
    await acc.signup(email=EMAIL, password=PW, client_ip=IP)
    fresh = link_token(mail)
    await acc.verify_email(fresh)
    with pytest.raises(InvalidRequestError):
        await acc.verify_email(fresh)


async def test_email_is_normalized(accounts: AccountsFactory,
                                   mail: FakeTransactionalMail) -> None:
    """邮箱去空白、转小写；不像邮箱的 400。"""
    acc = accounts()
    done = await _registered(acc, mail, email=" Me@Example.COM ")
    assert (await acc.login("me@example.com", PW)).owner_id == done.owner_id
    assert (await acc.login(" ME@example.com", PW)).owner_id == done.owner_id
    with pytest.raises(InvalidRequestError):
        await acc.signup(email="bad", password=PW, client_ip=IP)


async def test_password_only_stored_as_argon2id(
        accounts: AccountsFactory, mail: FakeTransactionalMail,
        directory: MemoryOwnerDirectory) -> None:
    """库里只有 argon2id 摘要，没有明文。"""
    acc = accounts()
    await _registered(acc, mail)
    login = await directory.find_login("password", EMAIL)
    assert login is not None and login.password_hash is not None
    assert login.password_hash.startswith("$argon2id$")
    assert PW not in login.password_hash
    assert login.verified_at is not None


async def test_lockout_after_five_failures(accounts: AccountsFactory,
                                           mail: FakeTransactionalMail,
                                           clock: AdjustableClock) -> None:
    """连错 5 次锁 15 分钟：锁定期内对的口令也不行，过了就好。"""
    acc = accounts()
    await _registered(acc, mail)
    for _ in range(5):
        with pytest.raises(AuthenticationError):
            await acc.login(EMAIL, "wrong password!!")
    with pytest.raises(AuthenticationError) as locked:
        await acc.login(EMAIL, PW)
    assert str(locked.value) == REJECTED
    clock.advance(timedelta(minutes=15))
    assert (await acc.login(EMAIL, PW)).owner_id


class _RecordingHashing:
    """记下 ``verify_absent`` 调用次数的口令摘要器（其余照真的算）。"""

    def __init__(self) -> None:
        """包一层低成本摘要器。"""
        self._real = cheap_hashing()
        self.absent_calls = 0

    async def hash(self, password: str) -> str:
        """照算摘要。"""
        return await self._real.hash(password)

    async def verify(self, stored: str, password: str) -> tuple[bool, str | None]:
        """照常核对。"""
        return await self._real.verify(stored, password)

    async def verify_absent(self, password: str) -> None:
        """记一次，再照常算。"""
        self.absent_calls += 1
        await self._real.verify_absent(password)


async def test_unknown_and_wrong_password_look_the_same(
        accounts: AccountsFactory, mail: FakeTransactionalMail) -> None:
    """无此人与口令错：同一种异常、同一句话；无此人也算一次摘要。"""
    rec = _RecordingHashing()
    acc = accounts(hashing=rec)  # type: ignore[arg-type]
    await _registered(acc, mail)
    with pytest.raises(AuthenticationError) as wrong:
        await acc.login(EMAIL, "wrong password!!")
    assert rec.absent_calls == 0
    with pytest.raises(AuthenticationError) as unknown:
        await acc.login("nobody@example.com", PW)
    assert rec.absent_calls == 1
    assert type(wrong.value) is type(unknown.value)
    assert str(wrong.value) == str(unknown.value) == REJECTED


@pytest.mark.parametrize("password", [PW, "wrong password!!"])
async def test_login_racing_erasure_is_rejected_not_404(
        accounts: AccountsFactory, mail: FakeTransactionalMail,
        directory: MemoryOwnerDirectory, monkeypatch: pytest.MonkeyPatch,
        password: str) -> None:
    """登录方式在核对口令的当口被注销删掉：照样是那句 401，不漏出 404「登录方式不存在」。"""
    acc = accounts()
    await _registered(acc, mail)

    async def vanished(*args: object, **kwargs: object) -> None:
        """注销工作者刚删了这一行。"""
        raise NotFoundError("登录方式不存在")

    monkeypatch.setattr(directory, "reset_login_failures", vanished)
    monkeypatch.setattr(directory, "record_login_failure", vanished)
    with pytest.raises(AuthenticationError) as rejected:
        await acc.login(EMAIL, password)
    assert str(rejected.value) == REJECTED


async def test_locked_login_still_spends_a_hash(accounts: AccountsFactory,
                                                mail: FakeTransactionalMail) -> None:
    """锁定期内的登录也先算一次摘要（verify_absent），耗时与无此人相近。"""
    rec = _RecordingHashing()
    acc = accounts(hashing=rec)  # type: ignore[arg-type]
    await _registered(acc, mail)
    for _ in range(5):
        with pytest.raises(AuthenticationError):
            await acc.login(EMAIL, "wrong password!!")
    assert rec.absent_calls == 0
    with pytest.raises(AuthenticationError):
        await acc.login(EMAIL, PW)
    assert rec.absent_calls == 1


async def test_signup_policy(accounts: AccountsFactory, mail: FakeTransactionalMail) -> None:
    """closed、invite 不带令牌拒；带设置令牌直接登录，令牌只能用一次。"""
    closed = accounts("closed")
    with pytest.raises(SignupClosed) as e:
        await closed.signup(email=EMAIL, password=PW, client_ip=IP)
    assert e.value.code == "signup_closed" and e.value.status == 403
    with pytest.raises(SignupClosed):
        await accounts("invite").signup(email=EMAIL, password=PW, client_ip=IP)
    token = await closed.issue_token("setup", ttl=SETUP_TTL)
    done = await closed.signup(email=EMAIL, password=PW, setup_token=token, client_ip=IP)
    assert done is not None and done.created is True
    assert mail.sent == []
    assert (await closed.login(EMAIL, PW)).owner_id == done.owner_id
    with pytest.raises(InvalidRequestError):
        await closed.signup(email="you@example.com", password=PW, setup_token=token,
                            client_ip=IP)


async def test_invite_token_bound_to_email(accounts: AccountsFactory) -> None:
    """带邮箱的邀请只给那个邮箱用；用错邮箱不作废邀请。"""
    acc = accounts("invite")
    token = await acc.issue_token("invite", email="Friend@Example.com",
                                  ttl=timedelta(days=7))
    with pytest.raises(InvalidRequestError):
        await acc.signup(email=EMAIL, password=PW, setup_token=token, client_ip=IP)
    done = await acc.signup(email="friend@example.com", password=PW, setup_token=token,
                            client_ip=IP)
    assert done is not None


async def test_existing_email_gets_reset_notice(
        accounts: AccountsFactory, mail: FakeTransactionalMail,
        directory: MemoryOwnerDirectory) -> None:
    """已注册的邮箱再注册：照样回 None，改发一封找回信，主人数不变。"""
    acc = accounts()
    await _registered(acc, mail)
    before = await directory.owners_with_status("active")
    assert await acc.signup(email=" ME@example.com", password=PW2, client_ip=IP) is None
    assert mail.sent[-1].purpose == "reset_password"
    assert mail.sent[-1].subject == "你已经有玄圃账号了"
    assert "/reset-password#token=" in mail.sent[-1].body
    assert await directory.owners_with_status("active") == before


async def test_signup_rate_limit_per_ip(accounts: AccountsFactory,
                                        clock: AdjustableClock) -> None:
    """同一 IP 每小时至多 10 次注册；别的 IP 不受影响；过一小时恢复。"""
    acc = accounts()
    for i in range(10):
        await acc.signup(email=f"u{i}@example.com", password=PW, client_ip=IP)
    with pytest.raises(SignupThrottled) as e:
        await acc.signup(email="u10@example.com", password=PW, client_ip=IP)
    assert e.value.status == 429 and e.value.code == "rate_limited"
    assert await acc.signup(email="v@example.com", password=PW, client_ip="10.0.0.2") is None
    clock.advance(timedelta(hours=1))
    assert await acc.signup(email="u10@example.com", password=PW, client_ip=IP) is None


async def test_forgot_and_reset_kills_sessions(
        accounts: AccountsFactory, mail: FakeTransactionalMail, clock: AdjustableClock) -> None:
    """找回不透露邮箱；重置后全部会话作废，新口令能登录；重置链接 1 小时失效。"""
    acc = accounts()
    await _registered(acc, mail)
    s1, s2 = await acc.login(EMAIL, PW), await acc.login(EMAIL, PW)
    sent = len(mail.sent)
    await acc.forgot_password("nobody@x.com", client_ip=IP)
    assert len(mail.sent) == sent
    await acc.forgot_password(" Me@Example.com", client_ip=IP)
    assert len(mail.sent) == sent + 1 and mail.sent[-1].purpose == "reset_password"
    assert mail.sent[-1].subject == "重置玄圃口令"
    await acc.reset_password(link_token(mail), PW2)
    assert await acc.authenticate(s1.token) is None
    assert await acc.authenticate(s2.token) is None
    assert (await acc.login(EMAIL, PW2)).owner_id == s1.owner_id
    with pytest.raises(AuthenticationError):
        await acc.login(EMAIL, PW)
    await acc.forgot_password(EMAIL, client_ip=IP)
    clock.advance(timedelta(hours=1))
    with pytest.raises(InvalidRequestError):
        await acc.reset_password(link_token(mail), "yet another secret")


async def test_forgot_hides_mail_failure(
        accounts: AccountsFactory, mail: FakeTransactionalMail,
        monkeypatch: pytest.MonkeyPatch) -> None:
    """重置信发不出去（没配发信）照常返回，认识与不认识的邮箱看不出差别。"""
    acc = accounts()
    await _registered(acc, mail)

    async def down(*_: object, **__: object) -> None:
        """总是发不出去。"""
        raise EmailNotConfiguredError("没配发信")

    monkeypatch.setattr(mail, "send", down)
    assert await acc.forgot_password(EMAIL, client_ip=IP) is None
    assert await acc.forgot_password("nobody@x.com", client_ip=IP) is None


async def test_forgot_bad_stored_address_still_quiet(
        accounts: AccountsFactory, mail: FakeTransactionalMail,
        monkeypatch: pytest.MonkeyPatch) -> None:
    """认识的账号存的地址带空白（过得了 normalize_email）：真事务邮件拒收，找回照常返回、不发信。"""
    acc = accounts()
    await _registered(acc, mail, email="a b@example.com")
    transport = RecordingTransport()
    real = SmtpTransactionalMail(transport, from_address="noreply@xuanpu.example")
    monkeypatch.setattr(mail, "send", real.send)
    assert await acc.forgot_password("a b@example.com", client_ip=IP) is None
    assert transport.sent == []


async def test_forgot_surfaces_non_mail_errors(
        accounts: AccountsFactory, mail: FakeTransactionalMail,
        monkeypatch: pytest.MonkeyPatch) -> None:
    """不是发信失败的平台错误（如存储）照常上抛，不被吞掉。"""
    acc = accounts()
    await _registered(acc, mail)

    class _StorageDown(PlatformError):
        """存储不可用。"""

        code = "storage_unavailable"
        status = 503

    async def broken(*_: object, **__: object) -> None:
        """总是存储出错。"""
        raise _StorageDown("存储不可用")

    monkeypatch.setattr(mail, "send", broken)
    with pytest.raises(_StorageDown):
        await acc.forgot_password(EMAIL, client_ip=IP)


async def test_forgot_replaces_older_reset_link(accounts: AccountsFactory,
                                                mail: FakeTransactionalMail) -> None:
    """同一主人只认最新的一条重置链接。"""
    acc = accounts()
    await _registered(acc, mail)
    await acc.forgot_password(EMAIL, client_ip=IP)
    old = link_token(mail)
    await acc.forgot_password(EMAIL, client_ip=IP)
    with pytest.raises(InvalidRequestError):
        await acc.reset_password(old, PW2)
    await acc.reset_password(link_token(mail), PW2)


async def test_reset_with_bad_password_keeps_link(accounts: AccountsFactory,
                                                  mail: FakeTransactionalMail) -> None:
    """新口令不合规则时链接不作废，改一个合格的还能用。"""
    acc = accounts()
    await _registered(acc, mail)
    await acc.forgot_password(EMAIL, client_ip=IP)
    token = link_token(mail)
    with pytest.raises(InvalidRequestError):
        await acc.reset_password(token, "short")
    with pytest.raises(InvalidRequestError):
        await acc.reset_password(token, EMAIL)
    await acc.reset_password(token, PW2)


async def test_reset_clears_lockout(accounts: AccountsFactory,
                                    mail: FakeTransactionalMail) -> None:
    """重置口令顺带解除锁定。"""
    acc = accounts()
    await _registered(acc, mail)
    for _ in range(5):
        with pytest.raises(AuthenticationError):
            await acc.login(EMAIL, "wrong password!!")
    await acc.forgot_password(EMAIL, client_ip=IP)
    await acc.reset_password(link_token(mail), PW2)
    assert (await acc.login(EMAIL, PW2)).owner_id


async def test_change_password_keeps_current_session(accounts: AccountsFactory,
                                                     mail: FakeTransactionalMail) -> None:
    """改口令留下当前会话、作废其余；旧口令错 401。"""
    acc = accounts()
    await _registered(acc, mail)
    s1, s2 = await acc.login(EMAIL, PW), await acc.login(EMAIL, PW)
    h1 = login_token_hash(s1.token)
    with pytest.raises(AuthenticationError) as wrong:
        await acc.change_password(s1.owner_id, "wrong password!!", PW2, keep_hash=h1)
    assert str(wrong.value) == REJECTED
    await acc.change_password(s1.owner_id, PW, PW2, keep_hash=h1)
    assert await acc.authenticate(s1.token) is not None
    assert await acc.authenticate(s2.token) is None
    assert (await acc.login(EMAIL, PW2)).owner_id == s1.owner_id


async def test_logout_and_sign_out_others(accounts: AccountsFactory,
                                          mail: FakeTransactionalMail) -> None:
    """注销后旧令牌立即失效；退出其他会话只留一条。"""
    acc = accounts()
    first = await _registered(acc, mail)
    s1, s2 = await acc.login(EMAIL, PW), await acc.login(EMAIL, PW)
    assert await acc.sign_out_others(s1.owner_id, login_token_hash(s1.token)) == 2
    assert await acc.authenticate(first.token) is None
    assert await acc.authenticate(s2.token) is None
    assert await acc.authenticate(s1.token) is not None
    await acc.logout(s1.token)
    assert await acc.authenticate(s1.token) is None


async def test_authenticate_rejects_inactive_owner(
        accounts: AccountsFactory, mail: FakeTransactionalMail,
        directory: MemoryOwnerDirectory) -> None:
    """主人不在 active 时会话认不出，口令也登录不了。"""
    acc = accounts()
    done = await _registered(acc, mail)
    await directory.set_status(done.owner_id, "erasing")
    assert await acc.authenticate(done.token) is None
    with pytest.raises(AuthenticationError):
        await acc.login(EMAIL, PW)


async def test_authenticate_touches_only_after_interval(
        accounts: AccountsFactory, mail: FakeTransactionalMail,
        directory: MemoryOwnerDirectory, clock: AdjustableClock) -> None:
    """``last_seen_at`` 只在超过节流间隔后才写。"""
    acc = accounts()
    done = await _registered(acc, mail)
    start = clock.now
    clock.advance(timedelta(minutes=1))
    found = await acc.authenticate(done.token)
    assert found is not None and found[0].last_seen_at == start
    clock.advance(timedelta(minutes=5))
    await acc.authenticate(done.token)
    s = await directory.session(login_token_hash(done.token), clock.now)
    assert s is not None and s[0].last_seen_at == clock.now


async def test_remove_last_login_method_refused(accounts: AccountsFactory,
                                                mail: FakeTransactionalMail,
                                                clock: AdjustableClock,
                                                directory: MemoryOwnerDirectory) -> None:
    """只剩一种登录方式不许删；不是自己的 404；有两种时能删一种。"""
    acc = accounts()
    done = await _registered(acc, mail)
    with pytest.raises(ConflictError) as e:
        await acc.remove_login_method(done.owner_id, "password", EMAIL)
    assert str(e.value) == "至少要留一种登录方式"
    with pytest.raises(NotFoundError):
        await acc.remove_login_method(done.owner_id, "google", "g-1")
    other = await _registered(acc, mail, email="you@example.com")
    with pytest.raises(NotFoundError):
        await acc.remove_login_method(done.owner_id, "password", "you@example.com")
    await directory.add_login(LoginMethod(owner_id=other.owner_id, kind="google",
                                          subject="g-1", verified_at=clock.now,
                                          created_at=clock.now))
    await acc.remove_login_method(other.owner_id, "password", "you@example.com")
    assert [x.kind for x in await directory.logins(other.owner_id)] == ["google"]


async def test_session_expires_after_ttl(accounts: AccountsFactory,
                                         mail: FakeTransactionalMail,
                                         clock: AdjustableClock) -> None:
    """会话 30 天到期，中途使用不延长。"""
    acc = accounts()
    done = await _registered(acc, mail)
    assert done.max_age == 30 * 86400
    clock.advance(timedelta(days=29))
    assert await acc.authenticate(done.token) is not None
    clock.advance(timedelta(days=1))
    assert await acc.authenticate(done.token) is None


async def test_start_session_for_desktop(accounts: AccountsFactory,
                                         mail: FakeTransactionalMail) -> None:
    """``start_session`` 给已有主人新开一条会话，记下客户端种类。"""
    acc = accounts()
    done = await _registered(acc, mail)
    desk = await acc.start_session(done.owner_id, client="desktop")
    found = await acc.authenticate(desk.token)
    assert found is not None and found[0].client == "desktop" and desk.created is False


def _placeholder_login(clock: AdjustableClock) -> LoginMethod:
    """注册用的口令登录方式（主人 id 由 ``register`` 填）。"""
    return LoginMethod(owner_id=OwnerId("own_placeholder"), kind="password", subject=EMAIL,
                       verified_at=clock.now, created_at=clock.now,
                       password_hash="$argon2id$placeholder", email=EMAIL)


async def test_register_rolls_back_shadow_tenant_on_login_taken(
        accounts: AccountsFactory, clock: AdjustableClock, directory: MemoryOwnerDirectory,
        control: InMemoryControlPlane, monkeypatch: pytest.MonkeyPatch) -> None:
    """登录方式被占：删掉刚建的影子租户再抛 ``LoginTaken``。"""
    taken = OwnerId("own_01JTAKEN0000000000000000000")
    await directory.create_owner(Owner(taken, "active", clock.now),
                                 LoginMethod(owner_id=taken, kind="password", subject=EMAIL,
                                             verified_at=clock.now, created_at=clock.now))
    fresh = OwnerId("own_01JFRESH0000000000000000000")
    monkeypatch.setattr(accounts_module, "new_owner_id", lambda: fresh)
    with pytest.raises(LoginTaken):
        await accounts().register(login=_placeholder_login(clock), display_name="x",
                                  email=EMAIL, locale="zh-CN", timezone="Asia/Shanghai",
                                  method="password")
    assert await control.get_tenant(fresh) is None
    assert await directory.get_owner(fresh) is None


async def test_register_rolls_back_owner_when_profile_fails(
        accounts: AccountsFactory, clock: AdjustableClock, directory: MemoryOwnerDirectory,
        control: InMemoryControlPlane, monkeypatch: pytest.MonkeyPatch) -> None:
    """资料写失败：删主人与影子租户再抛，不留半个主人。"""
    fresh = OwnerId("own_01JFRESH0000000000000000000")
    monkeypatch.setattr(accounts_module, "new_owner_id", lambda: fresh)
    with pytest.raises(InvalidRequestError):
        await accounts().register(login=_placeholder_login(clock), display_name="x",
                                  email=EMAIL, locale="zh-CN", timezone="Mars/Olympus",
                                  method="password")
    assert await directory.get_owner(fresh) is None
    assert await directory.find_login("password", EMAIL) is None
    assert await control.get_tenant(fresh) is None


async def test_register_without_login_for_migration(
        accounts: AccountsFactory, storage: MemoryStorage, control: InMemoryControlPlane) -> None:
    """迁移来的主人没有登录方式、不记 ``owner.Registered``。"""
    oid = await accounts().register(login=None, display_name="老员工", email=None,
                                    locale="zh-CN", timezone="Asia/Shanghai", method=None)
    assert await control.get_tenant(oid) is not None
    profile, _, _ = await ProfileStore(storage).read(scope_for(oid))
    assert profile.display_name == "老员工" and profile.email is None
    assert await storage.read(scope_for(oid), types=["owner.Registered"]) == []


async def test_later_signup_keeps_pending_verify_link(accounts: AccountsFactory,
                                                      mail: FakeTransactionalMail) -> None:
    """别人随后拿同一邮箱再注册，不作废真主人还没点的验证链接。"""
    acc = accounts()
    await acc.signup(email=EMAIL, password=PW, client_ip=IP)
    mine = link_token(mail)
    await acc.signup(email=EMAIL, password=PW2, client_ip="10.0.0.9")
    done = await acc.verify_email(mine)
    assert (await acc.login(EMAIL, PW)).owner_id == done.owner_id


async def test_already_registered_notice_keeps_pending_reset(
        accounts: AccountsFactory, mail: FakeTransactionalMail) -> None:
    """「你已有账号」那封信多签一张令牌，不作废主人手里的重置链接。"""
    acc = accounts()
    await _registered(acc, mail)
    await acc.forgot_password(EMAIL, client_ip=IP)
    mine = link_token(mail)
    await acc.signup(email=EMAIL, password=PW2, client_ip="10.0.0.9")
    assert mail.sent[-1].subject == "你已经有玄圃账号了"
    notice = link_token(mail)
    await acc.reset_password(mine, PW2)
    assert (await acc.login(EMAIL, PW2)).owner_id
    await acc.reset_password(notice, "a third long secret")


async def test_verify_payload_missing_key_is_invalid_link(accounts: AccountsFactory) -> None:
    """验证令牌的 payload 缺字段：按链接无效处理（400），不漏出 KeyError。"""
    acc = accounts()
    token = await acc.issue_token("verify_email", email=EMAIL, ttl=timedelta(hours=1),
                                  payload={"display_name": "x"})
    with pytest.raises(InvalidRequestError) as e:
        await acc.verify_email(token)
    assert str(e.value) == "链接无效或已过期"


async def test_register_compensation_failure_keeps_original_error(
        accounts: AccountsFactory, clock: AdjustableClock, directory: MemoryOwnerDirectory,
        control: InMemoryControlPlane, monkeypatch: pytest.MonkeyPatch,
        caplog: pytest.LogCaptureFixture) -> None:
    """补偿自己失败：记日志，抛出的仍是原来的 ``LoginTaken``。"""
    taken = OwnerId("own_01JTAKEN0000000000000000000")
    await directory.create_owner(Owner(taken, "active", clock.now),
                                 LoginMethod(owner_id=taken, kind="password", subject=EMAIL,
                                             verified_at=clock.now, created_at=clock.now))

    async def broken(tenant_id: str) -> None:
        """补偿删租户数据时出错。"""
        raise RuntimeError("控制面坏了")

    monkeypatch.setattr(control, "erase_tenant_data", broken)
    with caplog.at_level("ERROR", logger="server.kernel.owner.accounts"), \
            pytest.raises(LoginTaken):
        await accounts().register(login=_placeholder_login(clock), display_name="x",
                                  email=EMAIL, locale="zh-CN", timezone="Asia/Shanghai",
                                  method="password")
    assert "注册补偿失败" in caplog.text


async def test_register_compensates_on_cancel(
        accounts: AccountsFactory, clock: AdjustableClock, directory: MemoryOwnerDirectory,
        control: InMemoryControlPlane, monkeypatch: pytest.MonkeyPatch) -> None:
    """建目录时被取消：照样删掉影子租户。"""
    fresh = OwnerId("own_01JFRESH0000000000000000000")
    monkeypatch.setattr(accounts_module, "new_owner_id", lambda: fresh)
    entered = anyio.Event()

    async def hang(owner: Owner, login: LoginMethod | None) -> None:
        """进来后一直等，直到被取消。"""
        entered.set()
        await anyio.sleep_forever()

    monkeypatch.setattr(directory, "create_owner", hang)
    acc = accounts()
    async with anyio.create_task_group() as tg:
        tg.start_soon(lambda: acc.register(
            login=_placeholder_login(clock), display_name="x", email=EMAIL, locale="zh-CN",
            timezone="Asia/Shanghai", method="password"))
        await entered.wait()
        assert await control.get_tenant(fresh) is not None
        tg.cancel_scope.cancel()
    assert await control.get_tenant(fresh) is None


async def test_remove_login_method_normalizes_email(accounts: AccountsFactory,
                                                    mail: FakeTransactionalMail,
                                                    clock: AdjustableClock,
                                                    directory: MemoryOwnerDirectory) -> None:
    """口令方式的标识按邮箱规整后再找。"""
    acc = accounts()
    done = await _registered(acc, mail)
    await directory.add_login(LoginMethod(owner_id=done.owner_id, kind="google",
                                          subject="g-1", verified_at=clock.now,
                                          created_at=clock.now))
    await acc.remove_login_method(done.owner_id, "password", " ME@Example.com ")
    assert await directory.find_login("password", EMAIL) is None


async def test_setup_token_refused_once_owner_exists(accounts: AccountsFactory,
                                                     mail: FakeTransactionalMail) -> None:
    """已有主人后，设置令牌不再能建主人；邀请令牌不受影响。"""
    acc = accounts("closed")
    setup = await acc.issue_token("setup", ttl=SETUP_TTL)
    invite = await acc.issue_token("invite", ttl=timedelta(days=7))
    await acc.signup(email=EMAIL, password=PW, setup_token=await acc.issue_token(
        "setup", ttl=SETUP_TTL), client_ip=IP)
    with pytest.raises(InvalidRequestError) as e:
        await acc.signup(email="you@example.com", password=PW, setup_token=setup, client_ip=IP)
    assert str(e.value) == "链接无效或已过期"
    assert await acc.signup(email="you@example.com", password=PW, setup_token=invite,
                            client_ip=IP) is not None


async def test_forgot_limited_per_email(accounts: AccountsFactory, mail: FakeTransactionalMail,
                                        clock: AdjustableClock) -> None:
    """同一邮箱每小时至多 3 封找回信（换 IP 也一样）；超了静默不发，过一小时恢复。"""
    acc = accounts()
    await _registered(acc, mail)
    sent = len(mail.sent)
    for i in range(5):
        await acc.forgot_password(EMAIL, client_ip=f"198.51.100.{i}")
    assert len(mail.sent) == sent + 3
    clock.advance(timedelta(hours=1, seconds=1))
    await acc.forgot_password(EMAIL, client_ip="198.51.100.77")
    assert len(mail.sent) == sent + 4


async def test_forgot_limited_per_ip(accounts: AccountsFactory, mail: FakeTransactionalMail) -> None:
    """同一 IP 每小时至多 10 次（不管邮箱认不认识）；超了对真邮箱也静默不发，别的 IP 不受影响。"""
    acc = accounts()
    await _registered(acc, mail)
    sent = len(mail.sent)
    for i in range(10):
        await acc.forgot_password(f"nobody{i}@x.com", client_ip=IP)
    await acc.forgot_password(EMAIL, client_ip=IP)
    assert len(mail.sent) == sent
    await acc.forgot_password(EMAIL, client_ip="198.51.100.1")
    assert len(mail.sent) == sent + 1


async def test_forgot_with_malformed_email_is_silent(accounts: AccountsFactory,
                                                     mail: FakeTransactionalMail) -> None:
    """邮箱形状不对也照常返回、不发信：接口对任何输入都是 202，不透露邮箱规则以外的任何事。"""
    acc = accounts()
    for bad in ("not-an-email", "", "a" * 300 + "@x.com"):
        assert await acc.forgot_password(bad, client_ip=IP) is None
    assert mail.sent == []


async def test_verify_email_rechecks_signup_policy(
        accounts: AccountsFactory, mail: FakeTransactionalMail,
        directory: MemoryOwnerDirectory) -> None:
    """发信后策略改成不收：兑现时令牌作废、不建主人、403 ``signup_closed``。"""
    assert await accounts("open").signup(email=EMAIL, password=PW, client_ip=IP) is None
    token = link_token(mail)
    for policy in ("closed", "invite"):
        with pytest.raises(SignupClosed):
            await accounts(policy).verify_email(token)  # type: ignore[arg-type]
        # 第一次就把令牌吃掉了：换回 open 也兑现不了
        with pytest.raises(InvalidRequestError):
            await accounts("open").verify_email(token)
        assert await directory.has_owner() is False
        await accounts("open").signup(email=EMAIL, password=PW, client_ip=f"10.1.1.{len(policy)}")
        token = link_token(mail)


async def test_setup_token_restored_on_unexpected_register_error(
        accounts: AccountsFactory, monkeypatch: pytest.MonkeyPatch) -> None:
    """注册抛了 ``LoginTaken`` 以外的错：令牌放回去再抛，修好后还能兑现。"""
    acc = accounts("closed")
    token = await acc.issue_token("setup", ttl=SETUP_TTL)
    real = acc._register_password  # noqa: SLF001

    async def boom(form: object) -> OwnerId:
        """第一次注册失败。"""
        raise RuntimeError("目录挂了")

    monkeypatch.setattr(acc, "_register_password", boom)
    with pytest.raises(RuntimeError):
        await acc.signup(email=EMAIL, password=PW, setup_token=token, client_ip=IP)
    monkeypatch.setattr(acc, "_register_password", real)
    done = await acc.signup(email=EMAIL, password=PW, setup_token=token, client_ip=IP)
    assert done is not None and done.created is True


async def test_setup_token_restored_on_cancel(
        accounts: AccountsFactory, monkeypatch: pytest.MonkeyPatch) -> None:
    """注册中途被取消：令牌也放回去（屏蔽取消地放），之后还能兑现。"""
    acc = accounts("closed")
    token = await acc.issue_token("setup", ttl=SETUP_TTL)
    real = acc._register_password  # noqa: SLF001
    started = anyio.Event()

    async def hang(form: object) -> OwnerId:
        """挂住等被取消。"""
        started.set()
        await anyio.sleep_forever()
        raise AssertionError("不会走到这里")

    monkeypatch.setattr(acc, "_register_password", hang)
    async with anyio.create_task_group() as tg:
        async def run() -> None:
            """带令牌注册。"""
            await acc.signup(email=EMAIL, password=PW, setup_token=token, client_ip=IP)

        tg.start_soon(run)
        await started.wait()
        tg.cancel_scope.cancel()
    monkeypatch.setattr(acc, "_register_password", real)
    done = await acc.signup(email=EMAIL, password=PW, setup_token=token, client_ip=IP)
    assert done is not None
