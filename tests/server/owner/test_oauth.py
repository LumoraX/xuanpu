"""第三方登录流程：首次注册与再次登录、state 与 cookie、挂上、不自动合并、注册策略。"""

from __future__ import annotations

from dataclasses import dataclass
from datetime import timedelta
from typing import TYPE_CHECKING
from urllib.parse import parse_qs, urlsplit

import pytest

from server.kernel.errors import ConflictError
from server.kernel.owner.accounts import PLACEHOLDER_OWNER, SignupClosed
from server.kernel.owner.directory import LoginTaken
from server.kernel.owner.domain import INVITE_TTL, LoginMethod
from server.kernel.owner.google import GoogleClient, OAuthRejected
from server.kernel.owner.identity.feishu import FeishuClient
from server.kernel.owner.oauth import OAuthProvider, OAuthStart, OwnerOAuth, safe_return_to
from server.kernel.owner.scope_issuer import DirectoryScopeIssuer
from tests.server.owner.oauth_fakes import CLIENT_ID, FakeFeishu, FakeGoogle

if TYPE_CHECKING:
    from server.kernel.owner.accounts import OwnerAccounts
    from server.kernel.owner.directory_memory import MemoryOwnerDirectory
    from server.kernel.storage.memory import MemoryStorage
    from tests.server.owner.conftest import AccountsFactory, AdjustableClock


@dataclass
class Rig:
    """一套接好假服务端的第三方登录。"""

    oauth: OwnerOAuth
    accounts: OwnerAccounts
    google: FakeGoogle
    feishu: FakeFeishu

    async def begin(self, provider: OAuthProvider = "google", **kw: object) -> OAuthStart:
        """发起登录，并让假 Google 用这次的 nonce 签令牌。"""
        args: dict[str, object] = {"intent": "login", "return_to": None,
                                   "link_owner_id": None, "setup_token": None} | kw
        started = await self.oauth.start(provider, **args)  # type: ignore[arg-type]
        query = parse_qs(urlsplit(started.location).query)
        if provider == "google":
            self.google.nonce = query["nonce"][0]
        return started

    async def finish(self, started: OAuthStart, provider: OAuthProvider = "google", *,
                     state: str | None = None, cookie: str | None = None):  # noqa: ANN202
        """带着授权码回调。"""
        return await self.oauth.callback(provider, state=state or started.state,
                                         cookie_state=cookie or started.state, code="code-1")


@pytest.fixture
def make_rig(accounts: AccountsFactory, clock: AdjustableClock,
             directory: MemoryOwnerDirectory, storage: MemoryStorage):  # noqa: ANN201
    """造 Rig 的工厂，可选注册策略。"""

    def make(signup: str = "open") -> Rig:
        """按策略造。"""
        acc = accounts(signup)  # type: ignore[arg-type]
        google, feishu = FakeGoogle(clock()), FakeFeishu()
        oauth = OwnerOAuth(
            accounts=acc, directory=directory, issuer=DirectoryScopeIssuer(directory),
            storage=storage, settings=acc._settings,  # noqa: SLF001
            google=GoogleClient(CLIENT_ID, "s", transport=google.transport, clock=clock),
            feishu=FeishuClient(FakeFeishu.OPEN, FakeFeishu.ACCOUNTS, transport=feishu.transport,
                                timeout_seconds=5.0),
            feishu_app=("cli_app", "app-secret"), clock=clock)
        return Rig(oauth, acc, google, feishu)

    return make


async def test_google_first_registers_then_logs_in(make_rig) -> None:  # noqa: ANN001
    """首次 Google 登录注册，第二次认出同一位主人。"""
    rig = make_rig()
    first = await rig.finish(await rig.begin(return_to="/me"))
    assert first.signed_in is not None
    assert first.signed_in.created is True
    assert first.return_to == "/me"
    second = await rig.finish(await rig.begin())
    assert second.signed_in is not None
    assert second.signed_in.created is False
    assert second.signed_in.owner_id == first.signed_in.owner_id


async def test_feishu_first_registers_then_logs_in(make_rig) -> None:  # noqa: ANN001
    """飞书同理，按 union_id 认人。"""
    rig = make_rig()
    first = await rig.finish(await rig.begin("feishu"), "feishu")
    second = await rig.finish(await rig.begin("feishu"), "feishu")
    assert first.signed_in is not None
    assert second.signed_in is not None
    assert first.signed_in.created is True
    assert second.signed_in.created is False
    assert first.signed_in.owner_id == second.signed_in.owner_id


async def test_bad_state_rejected(make_rig) -> None:  # noqa: ANN001
    """state 缺失或没发起过。"""
    rig = make_rig()
    started = await rig.begin()
    with pytest.raises(OAuthRejected):
        await rig.oauth.callback("google", state=None, cookie_state=started.state, code="c")
    with pytest.raises(OAuthRejected):
        await rig.finish(started, state="forged", cookie="forged")


async def test_cookie_mismatch_rejected(make_rig) -> None:  # noqa: ANN001
    """cookie 里的 state 与回调的不同。"""
    rig = make_rig()
    started = await rig.begin()
    with pytest.raises(OAuthRejected):
        await rig.finish(started, cookie="other")
    with pytest.raises(OAuthRejected):
        await rig.oauth.callback("google", state=started.state, cookie_state=None, code="c")


async def test_attempt_single_use_and_expires(make_rig, clock: AdjustableClock) -> None:  # noqa: ANN001
    """尝试只能用一次，过 10 分钟作废；provider 不符也拒绝。"""
    rig = make_rig()
    started = await rig.begin()
    await rig.finish(started)
    with pytest.raises(OAuthRejected):
        await rig.finish(started)
    late = await rig.begin()
    clock.advance(timedelta(minutes=11))
    with pytest.raises(OAuthRejected):
        await rig.finish(late)
    wrong = await rig.begin()
    with pytest.raises(OAuthRejected):
        await rig.finish(wrong, "feishu")


async def test_bad_nonce_and_signature_via_callback(make_rig) -> None:  # noqa: ANN001
    """经回调，nonce 不符与签名不对同样被拒。"""
    rig = make_rig()
    started = await rig.begin()
    rig.google.nonce = "forged"
    with pytest.raises(OAuthRejected):
        await rig.finish(started)
    started = await rig.begin()
    rig.google.sign_with_other_key = True
    with pytest.raises(OAuthRejected):
        await rig.finish(started)


async def test_feishu_denied_rejected(make_rig) -> None:  # noqa: ANN001
    """飞书拒绝（不在应用可用范围）按拒绝处理。"""
    rig = make_rig()
    rig.feishu.token_status = 400
    rig.feishu.token_body = {"code": 20063, "error": "access_denied"}
    started = await rig.begin("feishu")
    with pytest.raises(OAuthRejected):
        await rig.finish(started, "feishu")


async def test_link_attaches_to_current_owner(make_rig, directory: MemoryOwnerDirectory) -> None:  # noqa: ANN001
    """已登录的主人挂上 Google；同一身份不能再挂给别人。"""
    rig = make_rig()
    me = await rig.accounts.register(
        login=_pw("a@x.com"), display_name="我", email="a@x.com", locale="zh-CN",
        timezone="Asia/Shanghai", method="password")
    other = await rig.accounts.register(
        login=_pw("b@x.com"), display_name="他", email="b@x.com", locale="zh-CN",
        timezone="Asia/Shanghai", method="password")
    done = await rig.finish(await rig.begin(intent="link", link_owner_id=me))
    assert done.linked is True
    assert done.signed_in is None
    assert {x.kind for x in await directory.logins(me)} == {"password", "google"}
    with pytest.raises(LoginTaken):
        await rig.finish(await rig.begin(intent="link", link_owner_id=other))


async def test_password_email_collision_not_merged(make_rig,  # noqa: ANN001
                                                   directory: MemoryOwnerDirectory) -> None:
    """Google 已验证邮箱与口令主人相同：不合并，拒绝。"""
    rig = make_rig()
    await rig.accounts.register(
        login=_pw("a@x.com"), display_name="我", email="a@x.com", locale="zh-CN",
        timezone="Asia/Shanghai", method="password")
    rig.google.email = "a@x.com"
    with pytest.raises(ConflictError):
        await rig.finish(await rig.begin())
    assert await _owner_count(directory) == 1


async def test_unverified_email_not_stored(make_rig, directory: MemoryOwnerDirectory) -> None:  # noqa: ANN001
    """邮箱没验证：不查冲突也不写进登录方式。"""
    rig = make_rig()
    await rig.accounts.register(
        login=_pw("a@x.com"), display_name="我", email="a@x.com", locale="zh-CN",
        timezone="Asia/Shanghai", method="password")
    rig.google.email, rig.google.email_verified = "a@x.com", False
    done = await rig.finish(await rig.begin())
    assert done.signed_in is not None
    (login,) = await directory.logins(done.signed_in.owner_id)
    assert login.email is None


async def test_signup_policy_applies_to_oauth(make_rig) -> None:  # noqa: ANN001
    """invite 策略：没令牌的新身份被拒；带邀请令牌的能注册，令牌用掉。"""
    rig = make_rig("invite")
    with pytest.raises(SignupClosed):
        await rig.finish(await rig.begin())
    invite = await rig.accounts.issue_token("invite", ttl=INVITE_TTL)
    done = await rig.finish(await rig.begin(setup_token=invite))
    assert done.signed_in is not None
    assert done.signed_in.created is True
    rig.google.sub = "g-sub-2"
    with pytest.raises(SignupClosed):
        await rig.finish(await rig.begin())
    rig.google.sub = "g-sub-1"
    again = await rig.finish(await rig.begin(setup_token=invite))  # 令牌已用，但已是老主人
    assert again.signed_in is not None
    assert again.signed_in.created is False


async def test_unconfigured_provider_not_found(make_rig) -> None:  # noqa: ANN001
    """没开通的登录方式。"""
    from server.kernel.errors import NotFoundError

    rig = make_rig()
    rig.oauth._google = None  # noqa: SLF001
    with pytest.raises(NotFoundError):
        await rig.begin()


def test_safe_return_to() -> None:
    """return_to 只收站内路径，防开放跳转。"""
    assert safe_return_to("/me") == "/me"
    for bad in ("//evil.com", "/\\evil", "https://evil", None, "me", "/a\nb", "/a\\b"):
        assert safe_return_to(bad) == "/"


def _pw(email: str) -> LoginMethod:
    """一个已验证的口令登录方式（owner_id 由 register 换）。"""
    from datetime import UTC, datetime

    now = datetime(2026, 11, 30, tzinfo=UTC)
    return LoginMethod(owner_id=PLACEHOLDER_OWNER, kind="password", subject=email,
                       verified_at=now, created_at=now, password_hash="h", email=email)


async def _owner_count(directory: MemoryOwnerDirectory) -> int:
    """目录里的主人数。"""
    return len(directory._owners)  # noqa: SLF001


async def test_link_refused_when_owner_not_active(make_rig,  # noqa: ANN001
                                                  directory: MemoryOwnerDirectory) -> None:
    """发起挂上之后主人进了注销：回调不挂，401，目录里没有新登录方式。"""
    rig = make_rig()
    me = await rig.accounts.register(
        login=_pw("a@x.com"), display_name="我", email="a@x.com", locale="zh-CN",
        timezone="Asia/Shanghai", method="password")
    started = await rig.begin(intent="link", link_owner_id=me)
    await directory.set_status(me, "erasing")
    with pytest.raises(OAuthRejected):
        await rig.finish(started)
    assert {x.kind for x in await directory.logins(me)} == {"password"}
