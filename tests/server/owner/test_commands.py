"""主人线「更多」里的设置命令与查询：登记、改资料与撤回、会话相关命令、注销门槛、查询不泄密。"""

from __future__ import annotations

import json
from dataclasses import dataclass, field
from datetime import timedelta
from typing import TYPE_CHECKING, Any

import pytest

from server.kernel.commands import InMemoryCommandBus
from server.kernel.gate.ports import Origin
from server.kernel.owner import events  # noqa: F401 —— 导入即登记事件类型
from server.kernel.owner.commands import ONLY_OWNER_SAID, owner_commands
from server.kernel.owner.deferred import Deferred
from server.kernel.owner.domain import AuthSession, LoginMethod
from server.kernel.owner.profiles import ProfileStore
from server.kernel.owner.session_context import CurrentSession, current_session
from server.kernel.scope import OWNER_LABEL, Actor, OwnerId, Scope
from tests.fakes.gate import FakeUndo, TableGate
from tests.fakes.models import FakeBudget
from tests.fakes.scheduler import FakeClock
from tests.fakes.scope import scope_for

if TYPE_CHECKING:
    from collections.abc import Iterator

    from server.kernel.owner.directory_memory import MemoryOwnerDirectory
    from server.kernel.storage.memory import MemoryStorage
    from tests.server.owner.conftest import AccountsFactory, AdjustableClock

EMAIL = "me@example.com"
HASH = "$argon2id$v=19$secret-hash-value"
NON_UNDOABLE = {"owner.change_password", "owner.remove_login_method", "owner.sign_out_others",
                "owner.request_export", "owner.delete_account"}


@dataclass
class FakeExports:
    """记下调用的导出请求端。"""

    requested: list[Scope] = field(default_factory=list)
    erased: list[Scope] = field(default_factory=list)

    async def request(self, scope: Scope) -> str:
        """记一次导出请求。"""
        self.requested.append(scope)
        return "exp_1"

    async def start_erasure(self, scope: Scope) -> None:
        """记一次注销。"""
        self.erased.append(scope)

    async def list_exports(self, scope: Scope) -> list[dict[str, Any]]:
        """列出已记的导出。"""
        return [{"export_id": "exp_1", "status": "ready", "requested_at": None,
                 "finished_at": None, "failed_exportable": None}]


@dataclass
class Env:
    """一位已注册主人与接好的命令总线。"""

    bus: InMemoryCommandBus
    undo: FakeUndo
    scope: Scope
    owner_id: OwnerId
    exports: FakeExports
    directory: MemoryOwnerDirectory
    storage: MemoryStorage
    clock: AdjustableClock


@pytest.fixture(autouse=True)
def _no_session() -> Iterator[None]:
    """每个用例开始时没有当前会话，结束后还原。"""
    token = current_session.set(None)
    yield
    current_session.reset(token)


@pytest.fixture
async def env(accounts: AccountsFactory, clock: AdjustableClock,
              directory: MemoryOwnerDirectory, storage: MemoryStorage) -> Env:
    """注册一位主人，把命令与查询登记到总线。"""
    acc = accounts()
    login = LoginMethod(owner_id=OwnerId("own_placeholder"), kind="password", subject=EMAIL,
                        verified_at=clock.now, created_at=clock.now, password_hash=HASH,
                        email=EMAIL)
    oid = await acc.register(login=login, display_name="小明", email=EMAIL, locale="zh-CN",
                             timezone="Asia/Shanghai", method="password")
    bus = InMemoryCommandBus(TableGate(FakeBudget()))
    undo = FakeUndo(FakeClock(clock.now), bus)
    exports = FakeExports()
    cmds, queries = owner_commands(
        accounts=acc, profiles=ProfileStore(storage), undo=Deferred(lambda: undo),
        exports=exports, directory=directory, clock=clock)
    for c in cmds:
        bus.register(c)
    for q in queries:
        bus.register_query(q)
    return Env(bus, undo, scope_for(oid), oid, exports, directory, storage, clock)


async def _add_session(e: Env, token_hash: str, *, age: timedelta = timedelta(0)) -> CurrentSession:
    """给主人加一条会话。"""
    at = e.clock.now - age
    await e.directory.create_session(AuthSession(
        token_hash=token_hash, owner_id=e.owner_id, client="web", created_at=at,
        expires_at=at + timedelta(days=30), last_seen_at=at))
    return CurrentSession(token_hash, at)


async def test_all_commands_register_on_bus(env: Env) -> None:
    """七条命令、四条查询都登记上；七个表单在 settings 栏；不可撤回的恰是那五条。"""
    forms = env.bus.forms("zh")
    assert len(forms) == 7
    assert {f.section for f in forms} == {"settings"}
    cmds, queries = owner_commands(
        accounts=None, profiles=None, undo=None, exports=env.exports,  # type: ignore[arg-type]
        directory=env.directory, clock=env.clock)
    assert len(cmds) == 7 and len(queries) == 4
    assert {c.name for c in cmds if not c.undoable} == NON_UNDOABLE
    assert {q.name for q in queries} == {"owner.profile", "owner.login_methods",
                                         "owner.sessions", "owner.exports"}


async def test_update_profile_and_undo(env: Env) -> None:
    """改时区成功并带撤回句柄；撤回恢复旧值；不认得的时区 ok=False。"""
    r = await env.bus.dispatch(env.scope, "owner.update_profile", {"timezone": "Europe/Berlin"})
    assert r.ok and r.undo is not None
    profile, _, _ = await ProfileStore(env.storage).read(env.scope)
    assert profile.timezone == "Europe/Berlin"
    undone = await env.undo.undo(env.scope, r.undo.undo_id)
    assert undone.ok
    profile, _, _ = await ProfileStore(env.storage).read(env.scope)
    assert profile.timezone == "Asia/Shanghai"
    bad = await env.bus.dispatch(env.scope, "owner.update_profile", {"timezone": "Mars/Olympus"})
    assert not bad.ok and bad.reason
    empty = await env.bus.dispatch(env.scope, "owner.update_profile", {})
    assert not empty.ok and empty.reason


async def test_update_preferences_and_undo(env: Env) -> None:
    """改皮肤与天眼成功并可撤回；坏皮肤名 ok=False。"""
    r = await env.bus.dispatch(env.scope, "owner.update_preferences",
                               {"skin": "control-center", "tianyan": True})
    assert r.ok and r.undo is not None
    _, prefs, _ = await ProfileStore(env.storage).read(env.scope)
    assert (prefs.skin, prefs.tianyan) == ("control-center", True)
    assert (await env.undo.undo(env.scope, r.undo.undo_id)).ok
    _, prefs, _ = await ProfileStore(env.storage).read(env.scope)
    assert (prefs.skin, prefs.tianyan) == ("courtyard", False)
    bad = await env.bus.dispatch(env.scope, "owner.update_preferences", {"skin": "Bad Skin"})
    assert not bad.ok


async def test_session_bound_commands_need_current_session(env: Env) -> None:
    """没有当前会话时 sign_out_others 回 ok=False；有了只删别的会话。"""
    mine = await _add_session(env, "h_mine")
    await _add_session(env, "h_other")
    r = await env.bus.dispatch(env.scope, "owner.sign_out_others", {})
    assert not r.ok and r.reason
    assert len(await env.directory.sessions(env.owner_id, env.clock.now)) == 2
    current_session.set(mine)
    r = await env.bus.dispatch(env.scope, "owner.sign_out_others", {})
    assert r.ok and r.data == {"signed_out": 1}
    left = await env.directory.sessions(env.owner_id, env.clock.now)
    assert [s.token_hash for s in left] == ["h_mine"]
    r = await env.bus.dispatch(env.scope, "owner.change_password",
                               {"current_password": "x" * 12, "new_password": "y" * 12})
    assert r.ok is False


async def test_change_password_wrong_current_is_not_ok(env: Env) -> None:
    """有会话但旧口令不对：ok=False，不抛。"""
    current_session.set(await _add_session(env, "h_mine"))
    r = await env.bus.dispatch(env.scope, "owner.change_password",
                               {"current_password": "wrong-password-1",
                                "new_password": "brand-new-password-1"})
    assert not r.ok and r.reason


async def test_remove_login_method_last_one_refused(env: Env) -> None:
    """只剩一种登录方式时摘不掉，ok=False。"""
    r = await env.bus.dispatch(env.scope, "owner.remove_login_method", {"kind": "password"})
    assert not r.ok and r.reason


async def test_request_export(env: Env) -> None:
    """request_export 回 export_id。"""
    r = await env.bus.dispatch(env.scope, "owner.request_export", {})
    assert r.ok and r.data == {"export_id": "exp_1"}
    assert await env.bus.query(env.scope, "owner.exports", {}) == [
        {"export_id": "exp_1", "status": "ready", "requested_at": None,
         "finished_at": None, "failed_exportable": None}]


async def test_delete_account_requires_recent_login_and_email(env: Env) -> None:
    """会话 11 分钟前建的、邮箱不符都 ok=False；都对才开始注销。"""
    current_session.set(await _add_session(env, "h_old", age=timedelta(minutes=11)))
    r = await env.bus.dispatch(env.scope, "owner.delete_account", {"email_confirmation": EMAIL})
    assert not r.ok and r.reason
    current_session.set(await _add_session(env, "h_new", age=timedelta(minutes=1)))
    r = await env.bus.dispatch(env.scope, "owner.delete_account",
                               {"email_confirmation": "other@example.com"})
    assert not r.ok
    assert env.exports.erased == []
    r = await env.bus.dispatch(env.scope, "owner.delete_account",
                               {"email_confirmation": f"  {EMAIL.upper()} "})
    assert r.ok
    assert env.exports.erased == [env.scope]


async def test_queries_never_leak_hashes(env: Env) -> None:
    """登录方式与会话查询的结果里没有口令摘要与会话摘要。"""
    mine = await _add_session(env, "h_secret_mine")
    await _add_session(env, "h_secret_other")
    current_session.set(mine)
    methods = await env.bus.query(env.scope, "owner.login_methods", {})
    sessions = await env.bus.query(env.scope, "owner.sessions", {})
    blob = json.dumps([methods, sessions], default=str)
    assert "$argon2id$" not in blob and "h_secret" not in blob
    assert methods[0]["kind"] == "password" and methods[0]["email"] == EMAIL
    assert sorted(s["current"] for s in sessions) == [False, True]
    profile = await env.bus.query(env.scope, "owner.profile", {})
    assert profile["display_name"] == "小明" and profile["skin"] == "courtyard"


@pytest.mark.parametrize(("name", "payload"), [
    ("owner.change_password", {"current_password": "x" * 12, "new_password": "y" * 12}),
    ("owner.remove_login_method", {"kind": "password"}),
    ("owner.sign_out_others", {}),
    ("owner.delete_account", {"email_confirmation": EMAIL}),
])
async def test_account_security_commands_refuse_butler(
        env: Env, name: str, payload: dict[str, Any]) -> None:
    """账号安全命令只认主人本人说的：管家的作用域即使带着当前会话也 ok=False。"""
    current_session.set(await _add_session(env, "h_mine"))
    butler = scope_for(env.owner_id, Actor("butler", "butler"))
    r = await env.bus.dispatch(butler, name, payload, origin=Origin.BUTLER_DRAFTED,
                                labels=[OWNER_LABEL])
    assert not r.ok and r.reason == ONLY_OWNER_SAID
    assert env.exports.erased == []
    assert len(await env.directory.sessions(env.owner_id, env.clock.now)) == 1
