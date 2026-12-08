"""主人线「更多」里的设置命令与查询。

七条命令、四条查询，表单都在 ``settings`` 栏。资料与偏好的修改可撤回（登记旧值为反向命令）；
改口令、摘登录方式、退出其他会话、要导出、注销不可撤回。用户能自己改正的错误（入参不合规、
旧口令不对、只剩一种登录方式……）一律返回 ``ok=False`` 与一句理由，不让异常漏出去。
需要「当前会话」的三条命令只能在登录的页面上用；改口令、摘登录方式、退出其他会话、注销四条账号安全命令
还要求执行者是主人本人且来源是 ``owner_said``，管家调用时回 ``ok=False``。
"""

from __future__ import annotations

from collections.abc import Awaitable, Callable
from datetime import timedelta
from typing import TYPE_CHECKING, Any, Protocol, cast

from pydantic import BaseModel

from server.kernel.commands import CommandContext, CommandResult, CommandSpec, QuerySpec
from server.kernel.errors import PlatformError
from server.kernel.forms import FormField, form_from_model
from server.kernel.gate.ports import EffectClass, Origin
from server.kernel.owner.command_models import (
    ChangePasswordInput,
    DeleteAccountInput,
    EmptyInput,
    RemoveLoginMethodInput,
    UpdatePreferencesInput,
    UpdateProfileInput,
)
from server.kernel.owner.deferred import Deferred, resolve
from server.kernel.owner.domain import normalize_email
from server.kernel.owner.session_context import CurrentSession, current_session

if TYPE_CHECKING:
    from datetime import datetime

    from server.kernel.gate.ports import UndoRegistry
    from server.kernel.owner.accounts import OwnerAccounts
    from server.kernel.owner.directory import OwnerDirectory
    from server.kernel.owner.profiles import ProfileStore
    from server.kernel.scope import Scope

RECENT_LOGIN = timedelta(minutes=10)
"""注销账号要求登录不超过这么久。"""
NEEDS_SESSION = "只能在登录的页面上操作"
ONLY_OWNER_SAID = "这件事只能由主人本人亲自在登录的页面上做，管家不能代办"

_Handler = Callable[["Scope", BaseModel, CommandContext], Awaitable[CommandResult]]


class ExportRequests(Protocol):
    """导出与注销的请求端（由导出工作者实现）。"""

    async def request(self, scope: Scope) -> str:
        """要一次导出，回导出号；已有进行中的就回那一个。"""
        ...

    async def start_erasure(self, scope: Scope) -> None:
        """开始注销这位主人。"""
        ...

    async def list_exports(self, scope: Scope) -> list[dict[str, Any]]:
        """导出记录：``{export_id, status, requested_at, finished_at, failed_exportable}``。"""
        ...


def _fail(reason: str) -> CommandResult:
    """用户可改正的失败：``ok=False`` 加一句理由。"""
    return CommandResult(ok=False, data={}, reason=reason)


def _need_session() -> CurrentSession | None:
    """当前登录会话；不在登录请求里为 ``None``。"""
    return current_session.get()


def _owner_said(scope: Scope, ctx: CommandContext) -> bool:
    """账号安全命令的门槛：执行者是主人本人，且来源是「主人自己说的」。"""
    return scope.actor.kind == "owner" and ctx.origin == Origin.OWNER_SAID


def _iso(at: datetime | None) -> str | None:
    """时间转 ISO 字符串。"""
    return None if at is None else at.isoformat()


def _guard(fn: _Handler) -> _Handler:
    """把处理函数里的平台错误（用户可改正的）转成 ``ok=False``。"""

    async def run(scope: Scope, model: BaseModel, ctx: CommandContext) -> CommandResult:
        """调处理函数，平台错误回一句理由。"""
        try:
            return await fn(scope, model, ctx)
        except PlatformError as e:
            return _fail(str(e))

    return run


def _spec(name: str, model: type[BaseModel], handler: _Handler, zh: str, en: str, *,
          change: str, undoable: bool,
          overrides: dict[str, FormField] | None = None) -> CommandSpec:
    """一条设置命令的共同写法。"""
    return CommandSpec(
        name=name, input_model=model, handler=_guard(handler),
        form=form_from_model(model, section="settings", overrides=overrides or {}),
        effect=EffectClass.OWNER_DOMAIN,
        title={"zh": zh, "en": en}, change=change,  # type: ignore[arg-type]
        touches=frozenset({"setting"}), undoable=undoable)


def _get_undo(undo: Deferred[UndoRegistry] | UndoRegistry) -> UndoRegistry:
    """取撤回登记处：``Deferred`` 就现取。"""
    return resolve(undo)


def owner_commands(*, accounts: OwnerAccounts, profiles: ProfileStore,
                   undo: Deferred[UndoRegistry] | UndoRegistry, exports: ExportRequests,
                   directory: Deferred[OwnerDirectory] | OwnerDirectory,
                   clock: Callable[[], datetime]) -> tuple[list[CommandSpec], list[QuerySpec]]:
    """造出七条命令与四条查询。"""
    h = _Handlers(accounts, profiles, undo, exports, directory, clock)
    cmds = [
        _spec("owner.update_profile", UpdateProfileInput, h.update_profile,
              "改资料", "Update profile", change="modify", undoable=True),
        _spec("owner.update_preferences", UpdatePreferencesInput, h.update_preferences,
              "改偏好", "Update preferences", change="modify", undoable=True, overrides={
                  "skin_prefs": FormField(
                      "skin_prefs", "textarea",
                      {"zh": "皮肤偏好（JSON）", "en": "Skin preferences (JSON)"}, False,
                  ),
              }),
        _spec("owner.change_password", ChangePasswordInput, h.change_password,
              "改口令", "Change password", change="modify", undoable=False),
        _spec("owner.remove_login_method", RemoveLoginMethodInput, h.remove_login_method,
              "摘掉登录方式", "Remove login method", change="delete", undoable=False),
        _spec("owner.sign_out_others", EmptyInput, h.sign_out_others,
              "退出其他会话", "Sign out other sessions", change="delete", undoable=False),
        _spec("owner.request_export", EmptyInput, h.request_export,
              "导出我的数据", "Export my data", change="none", undoable=False),
        _spec("owner.delete_account", DeleteAccountInput, h.delete_account,
              "注销账号", "Delete account", change="delete", undoable=False),
    ]
    q = _Queries(profiles, exports, directory, clock)
    queries = [
        QuerySpec("owner.profile", EmptyInput, q.profile),
        QuerySpec("owner.login_methods", EmptyInput, q.login_methods),
        QuerySpec("owner.sessions", EmptyInput, q.sessions),
        QuerySpec("owner.exports", EmptyInput, q.exports),
    ]
    return cmds, queries


class _Handlers:
    """七条命令的处理函数。"""

    def __init__(self, accounts: OwnerAccounts, profiles: ProfileStore,
                 undo: Deferred[UndoRegistry] | UndoRegistry, exports: ExportRequests,
                 directory: Deferred[OwnerDirectory] | OwnerDirectory,
                 clock: Callable[[], datetime]) -> None:
        """记下依赖。"""
        self._accounts = accounts
        self._profiles = profiles
        self._undo = undo
        self._exports = exports
        self._directory = directory
        self._clock = clock

    async def update_profile(self, scope: Scope, model: BaseModel,
                             ctx: CommandContext) -> CommandResult:
        """改资料：至少一项；登记旧值为反向命令。"""
        m = cast("UpdateProfileInput", model)
        changes = m.model_dump(exclude_none=True)
        if not changes:
            return _fail("至少改一项")
        old, _, _ = await self._profiles.read(scope)
        await self._profiles.update(scope, changes=changes, prefs={},
                                    event=("owner.ProfileChanged", {"fields": sorted(changes)}))
        inverse = {k: getattr(old, k) for k in changes}
        handle = await _get_undo(self._undo).register(
            scope, command="owner.update_profile", inverse=inverse, summary="恢复资料")
        return CommandResult(ok=True, data={"changed": sorted(changes)}, undo=handle)

    async def update_preferences(self, scope: Scope, model: BaseModel,
                                 ctx: CommandContext) -> CommandResult:
        """改偏好：至少一项；登记旧值为反向命令。"""
        m = cast("UpdatePreferencesInput", model)
        changes = m.model_dump(exclude_none=True)
        if not changes:
            return _fail("至少改一项")
        _, old, _ = await self._profiles.read(scope)
        await self._profiles.update(scope, changes={}, prefs=changes,
                                    event=("owner.ProfileChanged", {"fields": sorted(changes)}))
        inverse = {k: getattr(old, k) for k in changes}
        handle = await _get_undo(self._undo).register(
            scope, command="owner.update_preferences", inverse=inverse, summary="恢复偏好")
        return CommandResult(ok=True, data={"changed": sorted(changes)}, undo=handle)

    async def change_password(self, scope: Scope, model: BaseModel,
                              ctx: CommandContext) -> CommandResult:
        """改口令，留下当前会话。"""
        m = cast("ChangePasswordInput", model)
        if not _owner_said(scope, ctx):
            return _fail(ONLY_OWNER_SAID)
        cur = _need_session()
        if cur is None:
            return _fail(NEEDS_SESSION)
        await self._accounts.change_password(
            scope.owner_id, m.current_password.get_secret_value(),
            m.new_password.get_secret_value(), keep_hash=cur.token_hash)
        return CommandResult(ok=True, data={})

    async def remove_login_method(self, scope: Scope, model: BaseModel,
                                  ctx: CommandContext) -> CommandResult:
        """摘掉一种登录方式；没给标识时这种方式只有一个才删。"""
        m = cast("RemoveLoginMethodInput", model)
        if not _owner_said(scope, ctx):
            return _fail(ONLY_OWNER_SAID)
        subject = m.subject
        if subject is None:
            mine = [x for x in await _dir(self._directory).logins(scope.owner_id)
                    if x.kind == m.kind]
            if len(mine) != 1:
                return _fail("这种登录方式有多个或没有，请指明是哪一个")
            subject = mine[0].subject
        await self._accounts.remove_login_method(scope.owner_id, m.kind, subject)
        await self._profiles.append_event(scope, "owner.LoginMethodRemoved", {"kind": m.kind})
        return CommandResult(ok=True, data={})

    async def sign_out_others(self, scope: Scope, model: BaseModel,
                              ctx: CommandContext) -> CommandResult:
        """退出当前会话以外的全部会话。"""
        if not _owner_said(scope, ctx):
            return _fail(ONLY_OWNER_SAID)
        cur = _need_session()
        if cur is None:
            return _fail(NEEDS_SESSION)
        n = await self._accounts.sign_out_others(scope.owner_id, cur.token_hash)
        return CommandResult(ok=True, data={"signed_out": n})

    async def request_export(self, scope: Scope, model: BaseModel,
                             ctx: CommandContext) -> CommandResult:
        """要一次导出。"""
        return CommandResult(ok=True, data={"export_id": await self._exports.request(scope)})

    async def delete_account(self, scope: Scope, model: BaseModel,
                             ctx: CommandContext) -> CommandResult:
        """注销：要 10 分钟内登录过，且邮箱（没有邮箱填主人 id）对得上。"""
        m = cast("DeleteAccountInput", model)
        if not _owner_said(scope, ctx):
            return _fail(ONLY_OWNER_SAID)
        cur = _need_session()
        if cur is None:
            return _fail(NEEDS_SESSION)
        if self._clock() - cur.created_at > RECENT_LOGIN:
            return _fail("注销前请重新登录一次（需要 10 分钟内登录过）")
        profile, _, _ = await self._profiles.read(scope)
        if profile.email is None:
            ok = m.email_confirmation.strip() == scope.owner_id
        else:
            ok = normalize_email(m.email_confirmation) == normalize_email(profile.email)
        if not ok:
            return _fail("确认的邮箱不对")
        await self._exports.start_erasure(scope)
        return CommandResult(ok=True, data={})


def _dir(d: Deferred[OwnerDirectory] | OwnerDirectory) -> OwnerDirectory:
    """取目录：``Deferred`` 就现取。"""
    return resolve(d)


class _Queries:
    """四条只读查询；结果里没有摘要。"""

    def __init__(self, profiles: ProfileStore, exports: ExportRequests,
                 directory: Deferred[OwnerDirectory] | OwnerDirectory,
                 clock: Callable[[], datetime]) -> None:
        """记下依赖。"""
        self._profiles = profiles
        self._exports = exports
        self._directory = directory
        self._clock = clock

    async def profile(self, scope: Scope, params: BaseModel) -> dict[str, Any]:
        """资料加偏好；``skin_prefs`` 非空时一并返回以支持跨设备同步。"""
        p, prefs, _ = await self._profiles.read(scope)
        out: dict[str, Any] = {
            "display_name": p.display_name, "email": p.email, "locale": p.locale,
            "timezone": p.timezone, "skin": prefs.skin, "tianyan": prefs.tianyan,
        }
        if prefs.skin_prefs:
            out["skin_prefs"] = dict(prefs.skin_prefs)
        return out

    async def login_methods(self, scope: Scope, params: BaseModel) -> list[dict[str, Any]]:
        """登录方式：种类、邮箱、是否已验证、建立时间。"""
        return [{"kind": x.kind, "email": x.email, "verified": x.verified_at is not None,
                 "created_at": _iso(x.created_at)}
                for x in await _dir(self._directory).logins(scope.owner_id)]

    async def sessions(self, scope: Scope, params: BaseModel) -> list[dict[str, Any]]:
        """未过期的会话；不回令牌摘要，只标哪条是当前的。"""
        cur = current_session.get()
        rows = await _dir(self._directory).sessions(scope.owner_id, self._clock())
        return [{"client": s.client, "created_at": _iso(s.created_at),
                 "last_seen_at": _iso(s.last_seen_at),
                 "current": cur is not None and s.token_hash == cur.token_hash} for s in rows]

    async def exports(self, scope: Scope, params: BaseModel) -> list[dict[str, Any]]:
        """导出记录。"""
        return await self._exports.list_exports(scope)
