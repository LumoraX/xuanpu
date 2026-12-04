"""久不回的命令与查询的处理函数（设计稿第 4、5.8 节；契约稿第 12.3、13.2 节）。

- ``silence.update_settings`` 只许主人本人（拒绝清单之外的第二道）：先登记撤回（反向是同一命令带旧值）
  再在同一事务里写设置、发 ``SilenceSettingsChanged``；写不成丢掉句柄、原样抛出。改了只影响之后的事：
  结果的 ``pending_with_wait`` 是此刻还在 ``waiting`` 的件数，照原来说好的时间办。
- ``silence.hold`` 认主人与管家（管家只经本线扩展的 ``TurnHandle.run``，不进命令目录）：在等的事改成
  ``held``、取消定时，到点不结算、一直等主人定。
"""

from __future__ import annotations

from typing import TYPE_CHECKING, Any

import anyio

from server.contexts.governance.silence.adapters.documents import (
    iso,
    load_settings,
    load_watch,
    query_watches,
    save_settings,
    settings_or_default,
    update_watch,
)
from server.contexts.governance.silence.application.watcher import watch_json
from server.contexts.governance.silence.domain import watch as w
from server.contexts.governance.silence.domain.settings import SilenceSettings
from server.contexts.governance.silence.forms import (
    HOLD,
    SETTINGS_QUERY,
    UPDATE,
    WATCHES_QUERY,
    HoldInput,
    SettingsInput,
    SettingsParams,
    WatchesParams,
    query,
    spec,
)
from server.kernel.commands import CommandResult
from server.kernel.errors import ConflictError, NotFoundError, PermissionDeniedError
from server.kernel.gate.policy import is_tainted
from server.kernel.scope import OWNER_LABEL

if TYPE_CHECKING:
    from collections.abc import Callable

    from pydantic import BaseModel

    from server.contexts.governance.silence.application.deps import SilenceDeps
    from server.kernel.commands import CommandContext, CommandSpec, QuerySpec
    from server.kernel.gate.ports import UndoRegistry
    from server.kernel.scope import Scope


HOLD_TAINTED_REASON = "主人说先别自己办"
"""碰过外来内容的一轮里拦下时存的理由。"""


def _is_owner(scope: Scope) -> bool:
    """执行者是主人本人。"""
    return scope.actor.kind == "owner" and scope.actor.id == scope.owner_id


def settings_json(settings: SilenceSettings) -> dict[str, Any]:
    """``GET /v2/silence/settings`` 的形状。"""
    return {"enabled": settings.enabled, "hours": settings.hours,
            "updated_at": iso(settings.updated_at)}


class SilenceCommands:
    """两条命令、两条查询。"""

    def __init__(self, deps: SilenceDeps, *, undo: Callable[[], UndoRegistry],
                 default_hours: int) -> None:
        """注入共用依赖、撤回登记处与缺省时长。"""
        self._d = deps
        self._undo = undo
        self._default_hours = default_hours

    async def current(self, scope: Scope) -> SilenceSettings:
        """主人现在的设置（没改过是缺省）。"""
        return await settings_or_default(self._d.storage().documents, scope,
                                         self._default_hours)

    async def update_settings(self, scope: Scope, payload: BaseModel,
                              ctx: CommandContext) -> CommandResult:
        """主人改开关或时长；撤回即改回旧值。"""
        assert isinstance(payload, SettingsInput)
        if not _is_owner(scope):
            raise PermissionDeniedError("久不回的设置只能由主人本人改")
        old = await self.current(scope)
        new = SilenceSettings(
            enabled=old.enabled if payload.enabled is None else payload.enabled,
            hours=old.hours if payload.hours is None else payload.hours,
            updated_at=self._d.clock())
        handle = await self._undo().register(
            scope, command=UPDATE, inverse={"enabled": old.enabled, "hours": old.hours},
            summary="改回原来的久不回设置")
        try:
            await self._write(scope, new)
        except BaseException:
            with anyio.CancelScope(shield=True):
                await self._undo().discard(scope, handle.undo_id)
            raise
        waiting = await query_watches(self._d.storage().documents, scope,
                                      where={"state": "waiting"})
        return CommandResult(ok=True, data={**settings_json(new),
                                            "pending_with_wait": len(waiting)}, undo=handle)

    async def _write(self, scope: Scope, new: SilenceSettings) -> None:
        """同一事务写设置与 ``SilenceSettingsChanged``。"""
        async with self._d.storage().unit_of_work(scope) as uow:
            found = await load_settings(uow.documents, scope)
            await save_settings(uow.documents, scope, new,
                                version=None if found is None else found.version)
            uow.events.append("governance.SilenceSettingsChanged",
                              {"enabled": new.enabled, "hours": new.hours}, label=OWNER_LABEL)

    async def hold(self, scope: Scope, payload: BaseModel, ctx: CommandContext) -> CommandResult:
        """这件到点也别自己办，一直等主人定。"""
        assert isinstance(payload, HoldInput)
        if not (_is_owner(scope) or scope.actor.kind == "butler"):
            raise PermissionDeniedError("只有主人或管家能拦下在等的事")
        now = self._d.clock()
        # 碰过外来内容的一轮里，理由可能夹着外来原文：存固定的一句，不把它当主人的话记下
        reason = HOLD_TAINTED_REASON if is_tainted(ctx.labels) else payload.reason
        seen: list[str] = []

        def change(cur: w.SilenceWatch) -> w.SilenceWatch | None:
            """在等的改成 held；已拦下的不动；别的状态记下来报冲突。"""
            seen.append(cur.state)
            if cur.state == "held":
                return None
            if cur.state not in ("open", "waiting"):
                return None
            return w.hold(cur, reason, now)

        held = await update_watch(self._d.storage(), scope, payload.decision_id, change)
        if not seen:
            raise NotFoundError("没有这件在等的事")
        if held is None and seen[-1] != "held":
            raise ConflictError("这件已经不在等了")
        await self._d.cancel_timers(scope, payload.decision_id)
        found = await load_watch(self._d.storage().documents, scope, payload.decision_id)
        summary = "" if found is None else found.value.summary
        return CommandResult(ok=True, data={"decision_id": payload.decision_id,
                                            "state": "held", "summary": summary})

    async def q_settings(self, scope: Scope, params: BaseModel) -> dict[str, Any]:
        """``silence.settings``。"""
        return settings_json(await self.current(scope))

    async def q_watches(self, scope: Scope, params: BaseModel) -> dict[str, Any]:
        """``silence.watches``：在等的（缺省）或全部，最早建的在前。"""
        assert isinstance(params, WatchesParams)
        where = {"state": "waiting"} if params.state == "waiting" else None
        found = await query_watches(self._d.storage().documents, scope, where=where)
        return {"watches": [watch_json(v.value) for v in found]}

    def command_specs(self) -> list[CommandSpec]:
        """两条命令。"""
        return [
            spec(UPDATE, SettingsInput, self.update_settings,
                 ("改久不回的设置", "Change the no-reply setting"), "modify", undoable=True,
                 touches=frozenset({"setting"})),
            spec(HOLD, HoldInput, self.hold,
                 ("这件到点也别自己办", "Hold this until I decide"), "create", undoable=False,
                 touches=frozenset()),
        ]

    def query_specs(self) -> list[QuerySpec]:
        """两条查询。"""
        return [query(SETTINGS_QUERY, SettingsParams, self.q_settings),
                query(WATCHES_QUERY, WatchesParams, self.q_watches)]


__all__ = ["SilenceCommands", "settings_json"]
