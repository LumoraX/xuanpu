"""来源网关：写正本、合并读、按外部 id 找条目（设计稿 5.2）。

- **写**：``write`` 给每次写正本限时（``v1.agenda.source_write_timeout_seconds``，默认 10 秒），把
  「写不进去」的几种情况（可重试的写失败、要重新授权、超时、来源没接上）归成 ``WriteFailure``
  交给调用方存本地、排重试；``OutwardNotAllowed`` 不算写不进去，与其他异常一样原样往外抛。
- **读**：``read_events`` / ``read_todos`` 对这一类每一家来源各读一次，每家限时
  （``source_read_timeout_seconds``，默认 3 秒，设计稿第 7 节风险 2）；某一家读不到时记 warning、
  写进不可用名单，其余照常返回——不吞成空，也不抛。
- **找**：日历协议没有按 id 取的方法（第 8 节契约变更请求），``find_event`` 在一个两年多的窗口里找。

读外部的闸门与留痕由 L5 的来源适配器做；这里只保留结果上的 ``trust="external"`` 标签。
"""

from __future__ import annotations

import logging
from dataclasses import dataclass
from datetime import timedelta
from typing import TYPE_CHECKING, Literal, cast

import anyio

from server.kernel.connectors.sources import (
    CalendarSource,
    ReauthRequired,
    SourceNotConnected,
    SourceWriteFailed,
    TodoSource,
)
from server.kernel.errors import NotFoundError, PlatformError

if TYPE_CHECKING:
    from collections.abc import Awaitable, Callable
    from datetime import datetime

    from server.contexts.agenda.application.ports import AgendaPorts
    from server.kernel.connectors.sources import (
        ExternalEvent,
        ExternalTodo,
        SourceDirectory,
    )
    from server.kernel.scope import Scope

logger = logging.getLogger(__name__)

WriteFailureCode = Literal["source_write_failed", "reauth_required", "timeout", "not_connected"]
"""写不进正本的原因。"""

FIND_BEFORE = timedelta(days=366)
"""``find_event`` 往前找多远。"""

FIND_AFTER = timedelta(days=732)
"""``find_event`` 往后找多远。"""

_READ_ERRORS: tuple[type[BaseException], ...] = (PlatformError, TimeoutError, OSError)
"""读一家来源时算「这次没读到」的异常：平台错误（含要重新授权、没接上）、超时、网络错误。"""


@dataclass(frozen=True)
class WriteFailure:
    """一次写正本没写进去：原因与是哪一家。

    Attributes:
        code: ``source_write_failed``（来源说写失败）、``reauth_required``（授权失效）、
            ``timeout``（超时）、``not_connected``（来源没接上或取不到）。
        source_id: 写的是哪一家。
    """

    code: WriteFailureCode
    source_id: str


class SourceGateway:
    """事务与外部日历、待办来源之间的唯一通道。"""

    def __init__(self, directory: SourceDirectory, *, write_timeout: float,
                 read_timeout: float) -> None:
        """注入来源目录与两个超时（秒）。"""
        self._directory = directory
        self._write_timeout = write_timeout
        self._read_timeout = read_timeout

    async def primary(self, scope: Scope, kind: Literal["calendar", "todo"]) -> str | None:
        """这一类以哪一家为准；None 表示没连，只存玄圃自己的一份。"""
        return await self._directory.primary(scope, kind)

    def calendar(self, source_id: str) -> CalendarSource:
        """取一家日历来源。

        Raises:
            NotFoundError: 来源目录里取不到这一家。
        """
        return cast("CalendarSource", self._directory.get(source_id))

    def todos(self, source_id: str) -> TodoSource:
        """取一家待办来源。

        Raises:
            NotFoundError: 来源目录里取不到这一家。
        """
        return cast("TodoSource", self._directory.get(source_id))

    async def write[T](self, source_id: str,
                       call: Callable[[], Awaitable[T]]) -> T | WriteFailure:
        """限时写一次正本：写进去返回来源的结果，写不进去返回 ``WriteFailure``（并记 warning）。

        先看来源目录里还有没有这一家：取不到（已断开）归成 ``not_connected``。``call`` 自己抛的
        ``NotFoundError``（来源那边没有这一条）不是「没连上」，与 ``OutwardNotAllowed`` 及其他异常
        一样原样往外抛。
        """
        code: WriteFailureCode
        error: Exception
        try:
            self._directory.get(source_id)
            with anyio.fail_after(self._write_timeout):
                return await call()
        except SourceWriteFailed as exc:
            code, error = "source_write_failed", exc
        except ReauthRequired as exc:
            code, error = "reauth_required", exc
        except SourceNotConnected as exc:
            code, error = "not_connected", exc
        except NotFoundError as exc:
            if self._has(source_id):
                raise
            code, error = "not_connected", exc
        except TimeoutError as exc:
            code, error = "timeout", exc
        logger.warning("写正本 %s 没写进去（%s）：%s", source_id, code, error)
        return WriteFailure(code, source_id)

    def _has(self, source_id: str) -> bool:
        """来源目录里还取得到这一家。"""
        try:
            self._directory.get(source_id)
        except NotFoundError:
            return False
        return True

    async def read_events(self, scope: Scope, start: datetime,
                          end: datetime) -> tuple[list[ExternalEvent], tuple[str, ...]]:
        """读每一家日历里与 [start, end) 有交叠的日程。

        Returns:
            ``(日程, 这次没读到的来源)``：日程按来源顺序拼起来，同一 ``(source_id, external_id)``
            只留第一条；不可用名单按来源顺序、不重复。
        """
        found: list[ExternalEvent] = []
        unavailable: list[str] = []
        for source_id in await self._directory.sources(scope, "calendar"):
            try:
                with anyio.fail_after(self._read_timeout):
                    found.extend(await self.calendar(source_id).list_events(
                        scope, start=start, end=end))
            except _READ_ERRORS as exc:
                _mark_unavailable(unavailable, source_id, "日历", exc)
        return _unique(found), tuple(unavailable)

    async def read_todos(self, scope: Scope, *, include_done: bool,
                         ) -> tuple[list[ExternalTodo], tuple[str, ...]]:
        """读每一家待办来源；``include_done`` 照传给来源。返回形状同 ``read_events``。"""
        found: list[ExternalTodo] = []
        unavailable: list[str] = []
        for source_id in await self._directory.sources(scope, "todo"):
            try:
                with anyio.fail_after(self._read_timeout):
                    found.extend(await self.todos(source_id).list_todos(
                        scope, include_done=include_done))
            except _READ_ERRORS as exc:
                _mark_unavailable(unavailable, source_id, "待办", exc)
        return _unique(found), tuple(unavailable)

    async def find_event(self, scope: Scope, source_id: str, external_id: str, *,
                         now: datetime) -> ExternalEvent:
        """在 ``[now-366天, now+732天)`` 里按外部 id 找一条日程（限时同读）。

        Raises:
            NotFoundError: 来源取不到，或窗口里没有这一条。
            TimeoutError: 读超时；来源的其他错误也原样往外抛。
        """
        with anyio.fail_after(self._read_timeout):
            events = await self.calendar(source_id).list_events(
                scope, start=now - FIND_BEFORE, end=now + FIND_AFTER)
        for event in events:
            if event.external_id == external_id:
                return event
        raise NotFoundError(f"日程 {source_id}:{external_id} 不存在")

    async def find_todo(self, scope: Scope, source_id: str, external_id: str) -> ExternalTodo:
        """在这一家的全部待办（含已完成的）里按外部 id 找一条（限时同读）。

        Raises:
            NotFoundError: 来源取不到，或没有这一条。
            TimeoutError: 读超时；来源的其他错误也原样往外抛。
        """
        with anyio.fail_after(self._read_timeout):
            todos = await self.todos(source_id).list_todos(scope, include_done=True)
        for todo in todos:
            if todo.external_id == external_id:
                return todo
        raise NotFoundError(f"待办 {source_id}:{external_id} 不存在")


def gateway_for(ports: AgendaPorts) -> SourceGateway:
    """按端口包造来源网关：来源目录与 ``v1.agenda`` 里的两个超时。"""
    return SourceGateway(ports.sources,
                         write_timeout=ports.settings.source_write_timeout_seconds,
                         read_timeout=ports.settings.source_read_timeout_seconds)


def _mark_unavailable(unavailable: list[str], source_id: str, what: str,
                      error: BaseException) -> None:
    """记下这次没读到的一家：记 warning，按顺序、不重复地放进名单。"""
    logger.warning("读%s来源 %s 没读到（%s）：%s", what, source_id,
                   type(error).__name__, error)
    if source_id not in unavailable:
        unavailable.append(source_id)


def _unique[I: (ExternalEvent, ExternalTodo)](items: list[I]) -> list[I]:
    """同一 ``(source_id, external_id)`` 只留第一条，保持原顺序。"""
    seen: set[tuple[str, str]] = set()
    kept: list[I] = []
    for item in items:
        key = (item.source_id, item.external_id)
        if key not in seen:
            seen.add(key)
            kept.append(item)
    return kept


__all__ = [
    "FIND_AFTER",
    "FIND_BEFORE",
    "SourceGateway",
    "WriteFailure",
    "WriteFailureCode",
    "gateway_for",
]
