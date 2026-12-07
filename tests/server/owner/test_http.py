"""``/v2`` 主人接口：注册、验证、登录、我、导出、注销，经真的 ``create_app`` 与组合根。"""

from __future__ import annotations

import base64
import io
import zipfile
from contextlib import AsyncExitStack, asynccontextmanager
from dataclasses import replace
from datetime import UTC, datetime
from typing import TYPE_CHECKING, Any

import httpx

from server.api import create_app
from server.composition import compose_all
from server.kernel.config import ServerConfig
from server.kernel.errors import ConflictError
from server.kernel.export_runner import ExportRunner
from server.kernel.models.ports import ModelGateway
from server.kernel.notify.ports import TransactionalMail
from server.kernel.owner.directory import OwnerDirectory
from server.kernel.owner.identity.cookies import login_token_hash
from server.kernel.owner.legacy import LegacySessions
from server.kernel.owner.oauth import OwnerOAuth
from server.kernel.owner.ports import OwnerBootstrap
from server.kernel.scope import OwnerId
from tests.fakes.models import ScriptedModel
from tests.server.owner.conftest import link_token

if TYPE_CHECKING:
    from collections.abc import AsyncIterator

    import pytest

    from server.composition import Composer

KEY = base64.b64encode(b"k" * 32).decode()
MODULES = ["server.composition.core", "server.composition.owner",
           "tests.fakes.composition_filler"]
URL = "http://xuanpu.test"
WRITE = {"X-Requested-By": "xuanpu"}
PASSWORD = "correct horse battery"


def make_config(**owner: Any) -> ServerConfig:
    """第一版开着、配了 ``public_url``、注册开放的配置；``owner`` 覆盖 ``v1.owner`` 段。"""
    section = {"signup": "open"} | owner
    return ServerConfig.model_validate({
        "data_dir": "/var/lib/xuanpu", "root_key_hash": "a" * 64, "master_keys": {"k1": KEY},
        "primary_master_key": "k1", "public_url": URL,
        "v1": {"enabled": True, "owner": section}})


class Site:
    """一个跑起来的应用：造浏览器、取信、取端口。"""

    def __init__(self, app: Any, composer: Composer, stack: AsyncExitStack) -> None:
        """记下应用与收尾栈。"""
        self.app, self.composer, self._stack = app, composer, stack

    async def browser(self) -> httpx.AsyncClient:
        """一个带独立 cookie 罐的浏览器。"""
        http = httpx.AsyncClient(transport=httpx.ASGITransport(app=self.app), base_url=URL)
        self._stack.push_async_callback(http.aclose)
        return http

    def token(self) -> str:
        """最后一封信里的令牌。"""
        return link_token(self.composer.port(TransactionalMail))

    async def register(self, email: str, *, name: str = "甲") -> httpx.AsyncClient:
        """走完注册与验证，返回已登录的浏览器。"""
        http = await self.browser()
        body = {"email": email, "password": PASSWORD, "display_name": name}
        assert (await http.post("/v2/auth/signup", json=body, headers=WRITE)).status_code == 202
        done = await http.post("/v2/auth/verify-email", json={"token": self.token()},
                               headers=WRITE)
        assert done.status_code == 200, done.text
        return http


@asynccontextmanager
async def site(world: Any, cfg: ServerConfig | None = None) -> AsyncIterator[Site]:
    """起应用并进生命周期。"""
    composer = compose_all(cfg or make_config(), modules=MODULES)
    app = create_app(world.platform, composer=composer)
    async with AsyncExitStack() as stack:
        await stack.enter_async_context(app.router.lifespan_context(app))
        yield Site(app, composer, stack)


async def test_signup_verify_login_me(world: Any) -> None:
    """注册 202 → 邮件令牌验证得 cookie → 我；形状恰好是约定的键集合。"""
    async with site(world) as s:
        model = s.composer.port(ModelGateway)
        assert isinstance(model, ScriptedModel)
        model.info = replace(model.info, configured=False)
        http = await s.register("Me@Example.com")
        assert "xp_session" in http.cookies
        me = await http.get("/v2/me")
        assert me.status_code == 200
        body = me.json()
        expected_keys = {"owner_id", "email", "display_name", "locale", "timezone",
                         "model_configured", "login_methods", "preferences"}
        if s.composer.v3_active():
            expected_keys |= {"kind", "actor_owner_id", "managed_organizations"}
        assert set(body) == expected_keys
        assert body["email"] == "me@example.com" and body["display_name"] == "甲"
        assert body["preferences"] == {"skin": "courtyard", "tianyan": False}
        assert body["model_configured"] is False
        assert body["login_methods"] == [{"kind": "password", "email": "me@example.com",
                                          "verified": True}]
        login = await (await s.browser()).post(
            "/v2/auth/login", json={"email": "me@example.com", "password": PASSWORD},
            headers=WRITE)
        assert login.status_code == 200 and login.json()["owner_id"] == body["owner_id"]


async def test_login_failure_is_uniform_401(world: Any) -> None:
    """不存在的邮箱与错口令：都是 401，响应体相同。"""
    async with site(world) as s:
        await s.register("a@example.com")
        http = await s.browser()
        ghost = await http.post("/v2/auth/login", json={"email": "no@example.com",
                                                        "password": PASSWORD}, headers=WRITE)
        wrong = await http.post("/v2/auth/login", json={"email": "a@example.com",
                                                        "password": "wrong-password-1"},
                                headers=WRITE)
        assert ghost.status_code == wrong.status_code == 401
        assert ghost.json() == wrong.json()


async def test_csrf_rejected(world: Any) -> None:
    """带 cookie 的写请求：缺 X-Requested-By 403，Origin 不符 403，都对 200。"""
    async with site(world) as s:
        http = await s.register("a@example.com")
        url, body = "/v2/me/preferences", {"tianyan": True}
        assert (await http.put(url, json=body)).status_code == 403
        evil = await http.put(url, json=body, headers=WRITE | {"Origin": "http://evil.test"})
        assert evil.status_code == 403
        ok = await http.put(url, json=body, headers=WRITE | {"Origin": URL})
        assert ok.status_code == 200
        assert ok.json()["preferences"] == {"skin": "courtyard", "tianyan": True}
        bad = await http.put(url, json={"skin": "Bad Skin!"}, headers=WRITE)
        assert bad.status_code == 400


async def test_scope_is_session_owner(world: Any) -> None:
    """A 的 cookie 看到 A；A 取 B 的导出号 404。"""
    async with site(world) as s:
        a = await s.register("a@example.com")
        b = await s.register("b@example.com")
        assert (await a.get("/v2/me")).json()["email"] == "a@example.com"
        assert (await b.get("/v2/me")).json()["email"] == "b@example.com"
        export_id = (await b.post("/v2/me/export", headers=WRITE)).json()["export_id"]
        assert (await a.get(f"/v2/me/export/{export_id}")).status_code == 404
        assert (await b.get(f"/v2/me/export/{export_id}")).status_code == 200


async def test_delete_then_cookie_is_401(world: Any) -> None:
    """注销 202 并清 cookie；同一 cookie 再取 401。"""
    async with site(world) as s:
        http = await s.register("a@example.com")
        cookie = http.cookies["xp_session"]
        bad = await http.post("/v2/me/delete", json={"email_confirmation": "x@example.com"},
                              headers=WRITE)
        assert bad.status_code == 400
        done = await http.post("/v2/me/delete", json={"email_confirmation": "A@example.com"},
                               headers=WRITE)
        assert done.status_code == 202
        stale = httpx.AsyncClient(transport=httpx.ASGITransport(app=s.app), base_url=URL,
                                  cookies={"xp_session": cookie})
        async with stale:
            assert (await stale.get("/v2/me")).status_code == 401


async def test_logout_and_change_password_invalidate(world: Any) -> None:
    """登出后 cookie 401；改口令后其他会话 401、当前会话仍 200。"""
    async with site(world) as s:
        first = await s.register("a@example.com")
        second = await s.browser()
        login = {"email": "a@example.com", "password": PASSWORD}
        assert (await second.post("/v2/auth/login", json=login, headers=WRITE)).status_code == 200
        change = await first.post("/v2/commands/owner.change_password", headers=WRITE, json={
            "current_password": PASSWORD, "new_password": "another long passphrase"})
        assert change.status_code == 200 and change.json()["ok"] is True, change.text
        assert (await second.get("/v2/me")).status_code == 401
        assert (await first.get("/v2/me")).status_code == 200
        cookie = first.cookies["xp_session"]
        assert (await first.post("/v2/auth/logout", headers=WRITE)).status_code == 204
        stale = httpx.AsyncClient(transport=httpx.ASGITransport(app=s.app), base_url=URL,
                                  cookies={"xp_session": cookie})
        async with stale:
            assert (await stale.get("/v2/me")).status_code == 401
        nobody = await (await s.browser()).post("/v2/auth/logout", headers=WRITE)
        assert nobody.status_code == 204


async def test_export_flow_over_http(world: Any) -> None:
    """要导出 202；跑一轮后状态 ready，下载得 zip，里面有 manifest.json。"""
    async with site(world) as s:
        http = await s.register("a@example.com")
        me = (await http.get("/v2/me")).json()
        asked = await http.post("/v2/me/export", headers=WRITE)
        assert asked.status_code == 202
        export_id = asked.json()["export_id"]
        await s.composer.port(ExportRunner).run_export(me["owner_id"], export_id)
        status = await http.get(f"/v2/me/export/{export_id}")
        assert status.json()["status"] == "ready"
        download = await http.get(f"/v2/me/export/{export_id}", params={"download": "1"})
        assert download.headers["content-type"] == "application/zip"
        assert "attachment" in download.headers["content-disposition"]
        assert "manifest.json" in zipfile.ZipFile(io.BytesIO(download.content)).namelist()


async def test_signup_closed_without_token(world: Any) -> None:
    """closed：无令牌 403；带设置令牌 201；令牌再用 400。"""
    async with site(world, make_config(signup="closed")) as s:
        http = await s.browser()
        body = {"email": "a@example.com", "password": PASSWORD}
        assert (await http.post("/v2/auth/signup", json=body, headers=WRITE)).status_code == 403
        link = await s.composer.port(OwnerBootstrap).setup_link()
        assert link is not None
        token = link.split("#token=")[1]
        made = await http.post("/v2/auth/signup", json=body | {"setup_token": token},
                               headers=WRITE)
        assert made.status_code == 201 and "xp_session" in http.cookies
        again = await (await s.browser()).post(
            "/v2/auth/signup", json={"email": "b@example.com", "password": PASSWORD,
                                     "setup_token": token}, headers=WRITE)
        assert again.status_code == 400


async def test_oauth_start_and_bad_callback(world: Any) -> None:
    """Google：start 302 到授权页带 code_challenge 与 xp_oauth；无 cookie 回调 401；飞书未配 404。"""
    cfg = make_config(google={"client_id": "gid", "client_secret": "gsecret"})
    async with site(world, cfg) as s:
        http = await s.browser()
        start = await http.get("/v2/auth/oauth/google/start", follow_redirects=False)
        assert start.status_code == 302
        assert start.headers["location"].startswith("https://accounts.google.com/")
        assert "code_challenge=" in start.headers["location"]
        assert "xp_oauth=" in start.headers["set-cookie"]
        http.cookies.clear()
        bad = await http.get("/v2/auth/oauth/google/callback",
                             params={"state": "x", "code": "y"}, follow_redirects=False)
        assert bad.status_code == 401
        feishu = await http.get("/v2/auth/oauth/feishu/start", follow_redirects=False)
        assert feishu.status_code == 404
        link = await http.get("/v2/auth/oauth/google/start", params={"intent": "link"},
                              follow_redirects=False)
        assert link.status_code == 401


async def test_oauth_setup_token_only_via_post_body(world: Any) -> None:
    """``setup_token`` 不再走网址：GET 的查询串里带了也不进尝试；POST 体里的才存摘要，回 200 与地址。"""
    cfg = make_config(signup="closed", google={"client_id": "gid", "client_secret": "gsecret"})
    async with site(world, cfg) as s:
        directory = s.composer.port(OwnerDirectory)
        link = await s.composer.port(OwnerBootstrap).setup_link()
        assert link is not None
        token = link.split("#token=")[1]
        http = await s.browser()

        got = await http.get("/v2/auth/oauth/google/start",
                             params={"setup_token": token, "return_to": "/a"},
                             follow_redirects=False)
        assert got.status_code == 302
        state = http.cookies["xp_oauth"]
        attempt = await directory.take_attempt(login_token_hash(state), datetime.now(UTC))
        assert attempt is not None and attempt.setup_token_hash is None
        assert attempt.return_to == "/a"

        posted = await http.post("/v2/auth/oauth/google/start",
                                 json={"setup_token": token, "return_to": "/b"})
        assert posted.status_code == 200, posted.text
        assert posted.json()["location"].startswith("https://accounts.google.com/")
        assert "xp_oauth=" in posted.headers["set-cookie"]
        attempt = await directory.take_attempt(
            login_token_hash(http.cookies["xp_oauth"]), datetime.now(UTC))
        assert attempt is not None and attempt.setup_token_hash == login_token_hash(token)
        assert attempt.return_to == "/b"
        assert token not in posted.text


async def test_oauth_post_start_link_needs_session_and_csrf(world: Any) -> None:
    """POST 发起挂上：没登录 401；登录了但写请求不带防跨站头 403，带了 200。"""
    cfg = make_config(google={"client_id": "gid", "client_secret": "gsecret"})
    async with site(world, cfg) as s:
        anon = await s.browser()
        refused = await anon.post("/v2/auth/oauth/google/start", json={"intent": "link"})
        assert refused.status_code == 401
        http = await s.register("a@example.com")
        no_csrf = await http.post("/v2/auth/oauth/google/start", json={"intent": "link"})
        assert no_csrf.status_code == 403
        ok = await http.post("/v2/auth/oauth/google/start", json={"intent": "link"},
                             headers=WRITE)
        assert ok.status_code == 200 and "location" in ok.json()


async def test_forgot_malformed_email_is_202_without_mail(world: Any) -> None:
    """找回口令对形状不对的邮箱也是 202，不发信。"""
    async with site(world) as s:
        http = await s.browser()
        before = len(s.composer.port(TransactionalMail).sent)  # type: ignore[attr-defined]
        for bad in ("nope", "", "a" * 400):
            r = await http.post("/v2/auth/password/forgot", json={"email": bad}, headers=WRITE)
            assert r.status_code == 202
        assert len(s.composer.port(TransactionalMail).sent) == before  # type: ignore[attr-defined]


async def test_oauth_callback_clears_cookie_on_any_error(
        world: Any, monkeypatch: pytest.MonkeyPatch) -> None:
    """回调遇到 OAuthRejected 之外的平台错误（如撞登录方式的 409）也清 xp_oauth，错误体仍是标准信封。"""
    cfg = make_config(google={"client_id": "gid", "client_secret": "gsecret"})
    async with site(world, cfg) as s:
        http = await s.browser()
        oauth = s.composer.port(OwnerOAuth)

        async def boom(*_: Any, **__: Any) -> Any:
            """模拟登录方式已被别人占用。"""
            raise ConflictError("这个登录方式已被占用")

        monkeypatch.setattr(oauth, "callback", boom)
        r = await http.get("/v2/auth/oauth/google/callback",
                           params={"state": "x", "code": "y"}, follow_redirects=False)
        assert r.status_code == 409
        assert r.json()["error"]["code"] == "conflict"
        cleared = r.headers["set-cookie"]
        assert "xp_oauth=" in cleared and "Max-Age=0" in cleared


async def test_test_auth_still_works_for_tests(world: Any) -> None:
    """test_auth 开着：建一位主人后带 X-Test-Owner 能取我；没带仍 401。"""
    cfg = ServerConfig.model_validate(
        make_config().model_dump(mode="json") | {"v1": {
            "enabled": True, "test_auth": True, "owner": {"signup": "open"}}})
    async with site(world, cfg) as s:
        http = await s.register("a@example.com")
        owner_id = (await http.get("/v2/me")).json()["owner_id"]
        plain = await s.browser()
        assert (await plain.get("/v2/me")).status_code == 401
        ok = await plain.get("/v2/me", headers={"X-Test-Owner": owner_id})
        assert ok.status_code == 200 and ok.json()["owner_id"] == owner_id


async def test_cookie_writes_without_header_are_403(world: Any) -> None:
    """带 cookie 的注销、导出、登出缺 X-Requested-By 一律 403；带了才行。"""
    async with site(world) as s:
        http = await s.register("a@example.com")
        body = {"email_confirmation": "a@example.com"}
        assert (await http.post("/v2/me/export")).status_code == 403
        assert (await http.post("/v2/me/delete", json=body)).status_code == 403
        assert (await http.post("/v2/auth/logout")).status_code == 403
        assert (await http.get("/v2/me")).status_code == 200  # 没被误伤，会话还在
        assert (await http.post("/v2/me/export", headers=WRITE)).status_code == 202
        assert (await http.post("/v2/auth/logout", headers=WRITE)).status_code == 204


async def test_legacy_cookie_writes_need_header(world: Any,
                                                monkeypatch: pytest.MonkeyPatch) -> None:
    """旧 /v1 登录 cookie 认人的写请求同样要 X-Requested-By。"""
    async with site(world, make_config(accept_legacy_session=True)) as s:
        owner_id = (await (await s.register("a@example.com")).get("/v2/me")).json()["owner_id"]
        legacy = s.composer.port(LegacySessions)

        async def owner_for(_: str) -> OwnerId:
            """任何旧令牌都认成这位主人。"""
            return OwnerId(owner_id)

        monkeypatch.setattr(legacy, "owner_for", owner_for)
        http = await s.browser()
        http.cookies.set(legacy.cookie_name(), "legacy-token")
        assert (await http.get("/v2/me")).status_code == 200
        assert (await http.post("/v2/me/export")).status_code == 403
        assert (await http.post("/v2/me/export", headers=WRITE)).status_code == 202


async def test_no_public_url_means_no_cookies(world: Any) -> None:
    """没配 public_url：看着有效的 xp_session 也是 401，登录回 503。"""
    cfg = ServerConfig.model_validate(
        make_config().model_dump(mode="json") | {"public_url": None})
    async with site(world, cfg) as s:
        http = await s.browser()
        http.cookies.set("xp_session", "looks-valid-token")
        assert (await http.get("/v2/me")).status_code == 401
        login = await http.post("/v2/auth/login", json={"email": "a@example.com",
                                                        "password": PASSWORD}, headers=WRITE)
        assert login.status_code == 503


async def test_https_public_url_marks_cookie_secure(world: Any) -> None:
    """public_url 是 https：会话 cookie 带 Secure、HttpOnly、SameSite=Lax。"""
    cfg = ServerConfig.model_validate(
        make_config().model_dump(mode="json") | {"public_url": "https://xuanpu.test"})
    async with site(world, cfg) as s:
        http = await s.browser()
        body = {"email": "a@example.com", "password": PASSWORD}
        assert (await http.post("/v2/auth/signup", json=body, headers=WRITE)).status_code == 202
        done = await http.post("/v2/auth/verify-email", json={"token": s.token()}, headers=WRITE)
        cookie = done.headers["set-cookie"]
        assert "xp_session=" in cookie
        assert "Secure" in cookie and "HttpOnly" in cookie and "SameSite=lax" in cookie


async def test_forgot_always_202_even_when_throttled(world: Any) -> None:
    """找回口令被限速时接口仍回 202，不透露。"""
    async with site(world) as s:
        http = await s.browser()
        for _ in range(5):
            r = await http.post("/v2/auth/password/forgot", json={"email": "a@example.com"},
                                headers=WRITE)
            assert r.status_code == 202
