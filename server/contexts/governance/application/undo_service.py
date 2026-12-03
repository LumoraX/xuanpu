"""真撤回登记处 ``GovernedUndo``：30 天内一键撤回，并发只撤一次，结果不明就停下等主人。

状态机（文档 ``governance.undo`` 的 ``status``）：

- ``available``：可以撤；登记时就是它，反向命令没办成或抛错后回到它（之后可再试）；
- ``running``：正在撤；用版本号从 ``available`` 改过来，别的进程看到它就答「正在撤回」；
- ``done``：撤成了，快照（``inverse``）清空，之后再撤当作没有这个句柄；
- ``unknown``：派发超时或撤回的人被取消，做到哪一步不清楚；为免重复，这个句柄不再派发，
  也没有后续流程（提醒主人到原处核对），到期后由每日清理删掉；
- ``discarded``：丢弃了（「忘掉」或反向命令自己交回的句柄），快照清空。

存储规定同一上下文里不能嵌套事务，而命令总线的闸门会自己开事务，所以派发反向命令时不能开着
事务：先在一个事务里改成 ``running``，事务外派发，再在第二个事务里写结局。写结局屏蔽取消，
进程内的取消与超时都会写成 ``unknown``；进程在派发途中崩溃则可能停在 ``running``，之后同样
不会自己恢复；到期后每日清理会删掉 ``started_at`` 在 1 天前的 ``running`` 句柄，刚开始撤的
留到下一次。撤的过程中句柄被清掉时，``_settle`` 只记结局、不再改它。
"""

from __future__ import annotations

from dataclasses import dataclass, replace
from datetime import timedelta
from typing import TYPE_CHECKING, Any, Literal

import anyio
from ulid import ULID

from server.contexts.governance import events as _events  # noqa: F401 —— 导入即登记事件类型
from server.contexts.governance.adapters.documents import GovernanceDocuments, label_for
from server.contexts.governance.domain.models import RecordItem, UndoEntry
from server.contexts.governance.domain.summary import check_summary
from server.kernel.commands import CommandResult
from server.kernel.gate.ports import Origin, UndoExpired, UndoHandle, UndoNotFound
from server.kernel.storage.ports import VersionConflict

if TYPE_CHECKING:
    from collections.abc import Mapping
    from datetime import datetime

    from server.contexts.governance.application import Clock, Provider
    from server.kernel.commands import CommandBus
    from server.kernel.scope import Scope
    from server.kernel.storage.ports import Storage

UNDO_WINDOW = timedelta(days=30)
"""撤回期限（产品目标：30 天）。"""

UNDO_ACTION = "governance.undo"
"""撤回结局那行留痕的动作名。"""

EXPIRED = "超过 30 天了，撤不了"
BUSY = "正在撤回"
UNCLEAR_BEFORE = "上次撤回结果不明；为免重复不会再撤，请到原处核对"
UNCLEAR_NOW = "撤回结果不明；为免重复不会再撤，请到原处核对"
ERRORED = "反向命令出错，没撤成"

_GONE = frozenset({"done", "discarded"})
"""这两种状态对外当作没有这个句柄。"""

Status = Literal["available", "done", "unknown"]


@dataclass(frozen=True)
class _Outcome:
    """一次撤回的结局：句柄改成什么状态、留痕记什么结果、事件里的 ok 与理由。"""

    status: Status
    outcome: Literal["done", "failed", "unknown"]
    ok: bool
    reason: str | None


_DONE = _Outcome("done", "done", True, None)
_UNCLEAR = _Outcome("unknown", "unknown", False, UNCLEAR_NOW)
_ERRORED = _Outcome("available", "failed", False, ERRORED)


@dataclass
class _Flight:
    """进程内正在跑的一次撤回：同一（主人，撤回号）的后来者等它的结果。"""

    done: anyio.Event
    result: CommandResult | None = None
    error: Exception | None = None


def _answer(undo_id: str, reason: str) -> CommandResult:
    """不派发时交回的回答：``ok=False``，带撤回号与一句理由。"""
    return CommandResult(ok=False, data={"undo_id": undo_id}, reason=reason)


def _usable(found: tuple[UndoEntry, int] | None, undo_id: str,
            now: datetime) -> tuple[UndoEntry, int]:
    """没有、别人的、用掉的、丢弃的抛 ``UndoNotFound``；到期抛 ``UndoExpired``。"""
    if found is None or found[0].status in _GONE:
        raise UndoNotFound(f"撤回 {undo_id} 不存在")
    if now >= found[0].expires_at:
        raise UndoExpired(EXPIRED)
    return found


def _early_answer(entry: UndoEntry) -> CommandResult | None:
    """正在撤或上次结果不明：不派发，直接回答；可以撤返回 None。"""
    if entry.status == "running":
        return _answer(entry.id, BUSY)
    if entry.status == "unknown":
        return _answer(entry.id, UNCLEAR_BEFORE)
    return None


def _provenance(scope: Scope) -> dict[str, Any]:
    """派发反向命令的来源：主人本人不传；别的执行者以主人的意思、带本隔间主人标签。"""
    actor = scope.actor
    if actor.kind == "owner" and actor.id == scope.owner_id:
        return {}
    return {"origin": Origin.OWNER_SAID, "labels": (label_for(scope),)}


class GovernedUndo:
    """撤回登记处：句柄存成文档，撤回经命令总线派发反向命令（照样过闸、留痕）。"""

    def __init__(self, *, storage: Provider[Storage], bus: Provider[CommandBus],
                 clock: Clock, timeout_seconds: float = 30.0) -> None:
        """注入存储、命令总线、时钟与派发反向命令的超时（秒）。"""
        self._storage = storage
        self._bus = bus
        self._clock = clock
        self._timeout = timeout_seconds
        self._docs = GovernanceDocuments()
        self._flights: dict[tuple[str, str], _Flight] = {}

    async def register(self, scope: Scope, *, command: str, inverse: Mapping[str, Any],
                       summary: str) -> UndoHandle:
        """登记一次改动的反向命令，30 天后过期。

        不能在调用方的事务里调（存储不许同一上下文嵌套事务）：先登记拿句柄、再开自己的事务改
        数据；改失败就 ``discard`` 这个句柄。一个事务里写句柄、``governance.UndoRegistered``
        与一行 ``undo_registered`` 留痕。
        """
        check_summary(summary)
        now = self._clock()
        entry = UndoEntry(id=f"und_{ULID()}", command=command, inverse=dict(inverse),
                          summary=summary, status="available", created_at=now,
                          expires_at=now + UNDO_WINDOW)
        async with self._storage().unit_of_work(scope) as uow:
            await self._docs.put_undo(uow, scope, entry, expected_version=None)
            uow.events.append("governance.UndoRegistered", {
                "undo_id": entry.id, "command": command, "summary": summary,
                "expires_at": entry.expires_at}, label=label_for(scope))
            await self._docs.append_record(uow, scope, RecordItem(
                id=f"rec_{ULID()}", at=now, actor=scope.actor, kind="undo_registered",
                action=command, summary=summary, ref=entry.id, undo_id=entry.id))
        return UndoHandle(entry.id, entry.expires_at)

    async def undo(self, scope: Scope, undo_id: str) -> CommandResult:
        """撤回一次改动；进程内同一个句柄并发撤，只派发一次，大家拿同一个结果（或同一个异常）。

        没有、别人的、用掉的、丢弃的抛 ``UndoNotFound``；到期抛 ``UndoExpired``。
        """
        key = (str(scope.owner_id), undo_id)
        while (flight := self._flights.get(key)) is not None:
            await flight.done.wait()
            if flight.result is not None:
                return flight.result
            if flight.error is not None:
                raise flight.error
            # 领头的被取消了：它已把句柄写成 unknown，重新读状态来回答
        # 从查表到登记之间没有 await：同一进程里不会有两个领头的
        flight = _Flight(anyio.Event())
        self._flights[key] = flight
        try:
            flight.result = await self._perform(scope, undo_id)
            return flight.result
        except Exception as exc:
            flight.error = exc
            raise
        finally:
            del self._flights[key]
            flight.done.set()

    async def discard(self, scope: Scope, undo_id: str) -> bool:
        """丢弃句柄并清掉快照；没有、别人的、用掉的、丢弃过的返回 False。"""
        async with self._storage().unit_of_work(scope) as uow:
            found = await self._docs.undo(uow.documents, scope, undo_id)
            if found is None or found[0].status in _GONE:
                return False
            entry, version = found
            await self._docs.put_undo(uow, scope, replace(entry, status="discarded", inverse={}),
                                      expected_version=version)
        return True

    async def available(self, scope: Scope) -> list[UndoEntry]:
        """还能撤的句柄（可撤且没到期），新的在前；给 ``governance.undoables`` 查询用。"""
        return await self._docs.available_undos(self._storage().documents, scope,
                                                self._clock())

    async def _perform(self, scope: Scope, undo_id: str) -> CommandResult:
        """领头的那次撤回：先占住（改成 running），再派发。"""
        claimed = await self._claim(scope, undo_id)
        if isinstance(claimed, CommandResult):
            return claimed
        return await self._run(scope, claimed)

    async def _claim(self, scope: Scope, undo_id: str) -> UndoEntry | CommandResult:
        """检查能不能撤，能就带版本号改成 ``running``；别的进程抢先了答「正在撤回」。"""
        storage = self._storage()
        found = await self._docs.undo(storage.documents, scope, undo_id)
        entry, version = _usable(found, undo_id, self._clock())
        early = _early_answer(entry)
        if early is not None:
            return early
        running = replace(entry, status="running", started_at=self._clock())
        try:
            # 屏蔽取消：提交到一半被取消会说不清改没改成；取消留到派发时再处理
            with anyio.CancelScope(shield=True):
                async with storage.unit_of_work(scope) as uow:
                    await self._docs.put_undo(uow, scope, running, expected_version=version)
        except VersionConflict:
            return _answer(undo_id, BUSY)
        return running

    async def _run(self, scope: Scope, entry: UndoEntry) -> CommandResult:
        """事务外派发反向命令，按结局写回句柄；超时与被取消都记成结果不明。"""
        result: CommandResult | None = None
        try:
            with anyio.move_on_after(self._timeout):
                result = await self._bus().dispatch(scope, entry.command, entry.inverse,
                                                    **_provenance(scope))
        except Exception:
            # 处理函数抛错：总线已记 failed；句柄回到 available，原样抛出
            await self._settle(scope, entry, _ERRORED)
            raise
        except BaseException:
            # 撤回的人被取消：总线已把那次判定记成 unknown；句柄同样停在 unknown
            await self._settle(scope, entry, _UNCLEAR)
            raise
        if result is None:
            # 超时：总线已把那次判定记成 unknown；句柄同样停在 unknown，不再派发
            await self._settle(scope, entry, _UNCLEAR)
            return _answer(entry.id, UNCLEAR_NOW)
        if not result.ok:
            await self._settle(scope, entry,
                               _Outcome("available", "failed", False, result.reason))
            return result
        await self._settle(scope, entry, _DONE)
        if result.undo is not None:
            # 第一版不做重做：反向命令自己交回的句柄立即丢弃，也不再交给调用方
            with anyio.CancelScope(shield=True):
                await self.discard(scope, result.undo.undo_id)
            result = replace(result, undo=None)
        return result

    async def _settle(self, scope: Scope, entry: UndoEntry, out: _Outcome) -> None:
        """屏蔽取消，在一个事务里写结局：句柄状态、``UndoPerformed`` 与一行留痕。

        撤的过程中句柄若被丢弃（或清理删掉），不再改它的状态，只记结局。
        """
        storage = self._storage()
        with anyio.CancelScope(shield=True):
            async with storage.unit_of_work(scope) as uow:
                found = await self._docs.undo(uow.documents, scope, entry.id)
                if found is not None and found[0].status == "running":
                    current, version = found
                    settled = replace(
                        current, status=out.status,
                        inverse={} if out.status == "done" else current.inverse,
                        result={"ok": out.ok, "reason": out.reason})
                    await self._docs.put_undo(uow, scope, settled, expected_version=version)
                uow.events.append("governance.UndoPerformed", {
                    "undo_id": entry.id, "ok": out.ok, "reason": out.reason},
                    label=label_for(scope))
                await self._docs.append_record(uow, scope, RecordItem(
                    id=f"rec_{ULID()}", at=self._clock(), actor=scope.actor,
                    kind="undo_performed", action=UNDO_ACTION, summary=entry.summary,
                    outcome=out.outcome, ref=entry.id, undo_id=None))
