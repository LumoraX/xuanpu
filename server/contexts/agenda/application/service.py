"""``AgendaApi`` 的真实现：写方法经命令总线（闸门、留痕、撤回只在那里做一次），读方法走读模型。

来历怎么交给命令总线：

- 主人本人调：不传 ``origin``（命令总线定为 ``owner_said``）。
- 别的执行者（管家、匠人……）调：``create_*``、``set_reminder`` 带 ``labels=[label]``；``update_*``、
  ``complete_todo`` 把调用方给的 ``labels``、``origin`` 原样交上（第 2 波 I1，设计稿第 8 节 B2）。
  没给 ``origin`` 时按标签定——含外部内容、或没给标签（含空的，命令总线也按含外部内容算）为
  ``external_derived``，否则 ``butler_drafted``；修改没给标签会被闸门 R1 拒。别的执行者报
  ``origin=owner_said`` 直接抛 ``PermissionDeniedError``、不派发（「主人说的」只有主人本人能报）。

结果怎么还原：成功时用 ``data["item"]`` 还原值类型；被闸门拒抛 ``PermissionDeniedError``；因为有别人
参与而不办抛 ``OutwardNotAllowed``；其余不办（入参不合、来源写不进去）抛 ``AgendaRuleError``。
"""

from __future__ import annotations

from datetime import datetime
from typing import TYPE_CHECKING, Any, Literal

from server.contexts.agenda.api import UNSET, CalendarEvent, Reminder, Todo, Unset
from server.contexts.agenda.application.reader import AgendaReader
from server.contexts.agenda.application.views import label_from_json
from server.contexts.agenda.domain.errors import AgendaRuleError
from server.contexts.agenda.domain.records import require_aware
from server.kernel.connectors.sources import OutwardNotAllowed
from server.kernel.errors import PermissionDeniedError
from server.kernel.gate.ports import Origin
from server.kernel.scope import OWNER_LABEL

if TYPE_CHECKING:
    from collections.abc import Mapping, Sequence

    from server.contexts.agenda.api import AgendaApi, Conflict, TodaySummary
    from server.contexts.agenda.application.ports import PortsFn
    from server.kernel.scope import Label, Scope


def _time(value: Any) -> datetime | None:
    """结果里的 ISO 时间读回来。"""
    return None if value is None else datetime.fromisoformat(value)


def _todo(item: Mapping[str, Any]) -> Todo:
    """命令结果里的待办视图 → ``Todo``。"""
    return Todo(id=item["ref"], title=item["title"], due=_time(item["due"]),
                status=item["status"], matter_id=item["matter_id"],
                source=item["source_id"] or item["source"],
                label=label_from_json(item["label"]))


def _event(item: Mapping[str, Any]) -> CalendarEvent:
    """命令结果里的日程视图 → ``CalendarEvent``。"""
    start, end = _time(item["start"]), _time(item["end"])
    if start is None or end is None:
        raise ValueError("日程结果缺起止时间")
    return CalendarEvent(id=item["ref"], title=item["title"], start=start, end=end,
                         attendees=tuple(item["attendees"]),
                         source=item["source_id"] or item["source"],
                         label=label_from_json(item["label"]), busy=item["busy"])


def _reminder(item: Mapping[str, Any]) -> Reminder:
    """命令结果里的提醒记录 → ``Reminder``。"""
    at = _time(item["due_at"])
    if at is None:
        raise ValueError("提醒结果缺时间")
    return Reminder(id=item["id"], at=at, text=item["title"], matter_id=item["matter_id"],
                    status=item["status"])


def _given(**fields: Any) -> dict[str, Any]:
    """挑出不是 ``UNSET`` 的字段（``None`` 算给了，表示清空）。"""
    return {k: v for k, v in fields.items() if not isinstance(v, Unset)}


class AgendaService:
    """``AgendaApi`` 的真实现。"""

    def __init__(self, ports: PortsFn) -> None:
        """注入端口工厂（命令总线在组合收尾后才有，所以用时才取）。"""
        self._ports = ports
        self._reader = AgendaReader(ports)

    async def _dispatch(self, scope: Scope, name: str, payload: Mapping[str, Any], *,
                        labels: Sequence[Label] | None = None,
                        origin: Origin | None = None) -> dict[str, Any]:
        """经命令总线办一件事；不办就按模块文档抛错。"""
        is_owner = scope.actor.kind == "owner" and scope.actor.id == scope.owner_id
        if origin == Origin.OWNER_SAID and not is_owner:
            # 「主人说的」只有主人本人能报：别的执行者报了，留痕就成了主人没说过的话
            raise PermissionDeniedError(
                f"执行者 {scope.actor.kind}:{scope.actor.id} 不是主人本人，不能以「主人说的」办事")
        if origin is None and not is_owner:
            # 没给标签（含空的）与命令总线一样按含外部内容算
            external = not labels or any(label.trust == "external" for label in labels)
            origin = Origin.EXTERNAL_DERIVED if external else Origin.BUTLER_DRAFTED
        result = await self._ports().bus.dispatch(
            scope, name, payload, labels=None if labels is None else list(labels), origin=origin)
        if result.ok:
            return result.data
        reason = result.reason or "没办成"
        if result.decision_id is not None:
            raise PermissionDeniedError(reason)
        if result.data.get("refused") == "others":
            raise OutwardNotAllowed(reason)
        raise AgendaRuleError(reason)

    # ---- 待办 ----

    async def create_todo(self, scope: Scope, title: str, *, due: datetime | None = None,
                          matter_id: str | None = None, source: str = "owner",
                          label: Label = OWNER_LABEL) -> Todo:
        """新建待办（按正本规则）。"""
        require_aware(due)
        data = await self._dispatch(scope, "agenda.create_todo", {
            "title": title, "due": due, "matter_id": matter_id, "source": source}, labels=[label])
        return _todo(data["item"])

    async def update_todo(self, scope: Scope, todo_id: str, *, title: str | Unset = UNSET,
                          due: datetime | None | Unset = UNSET,
                          matter_id: str | None | Unset = UNSET,
                          labels: Sequence[Label] | None = None,
                          origin: Origin | None = None) -> Todo:
        """改待办：``UNSET`` 不动，``None`` 清空；带着来历交给命令总线。"""
        if isinstance(due, datetime):
            require_aware(due)
        data = await self._dispatch(scope, "agenda.update_todo", {
            "todo_id": todo_id, **_given(title=title, due=due, matter_id=matter_id)},
            labels=labels, origin=origin)
        return _todo(data["item"])

    async def complete_todo(self, scope: Scope, todo_id: str, *,
                            labels: Sequence[Label] | None = None,
                            origin: Origin | None = None) -> Todo:
        """标为完成；带着来历交给命令总线。"""
        data = await self._dispatch(scope, "agenda.complete_todo", {"todo_id": todo_id},
                                    labels=labels, origin=origin)
        return _todo(data["item"])

    async def list_todos(self, scope: Scope, *, due_before: datetime | None = None,
                         status: Literal["open", "done"] | None = None) -> list[Todo]:
        """合并后的待办。"""
        require_aware(due_before)
        views, _ = await self._reader.list_todos(scope, status=status, due_before=due_before)
        return [v.to_api() for v in views]

    # ---- 日程 ----

    async def create_event(self, scope: Scope, title: str, start: datetime, end: datetime, *,
                           attendees: tuple[str, ...] = (), source: str = "owner",
                           label: Label = OWNER_LABEL) -> CalendarEvent:
        """新建日程；带了别人时交回只有主人的占位日程（邀请草稿另存，由主人自己发）。"""
        require_aware(start, end)
        data = await self._dispatch(scope, "agenda.create_event", {
            "title": title, "start": start, "end": end, "attendees": list(attendees),
            "source": source}, labels=[label])
        return _event(data["item"])

    async def update_event(self, scope: Scope, event_id: str, *, title: str | Unset = UNSET,
                           start: datetime | Unset = UNSET, end: datetime | Unset = UNSET,
                           attendees: tuple[str, ...] | Unset = UNSET,
                           labels: Sequence[Label] | None = None,
                           origin: Origin | None = None) -> CalendarEvent:
        """改日程：``UNSET`` 不动；带着来历交给命令总线。"""
        for value in (start, end):
            if isinstance(value, datetime):
                require_aware(value)
        changes = _given(title=title, start=start, end=end, attendees=attendees)
        if "attendees" in changes:
            changes["attendees"] = list(changes["attendees"])
        data = await self._dispatch(scope, "agenda.update_event",
                                    {"event_id": event_id, **changes},
                                    labels=labels, origin=origin)
        return _event(data["item"])

    async def list_events(self, scope: Scope, start: datetime,
                          end: datetime) -> list[CalendarEvent]:
        """合并后与区间有交集的日程，按开始时间排。"""
        require_aware(start, end)
        views, _ = await self._reader.list_events(scope, start, end)
        return [v.to_api() for v in views]

    # ---- 提醒、撞车、今天 ----

    async def set_reminder(self, scope: Scope, at: datetime, text: str, *,
                           matter_id: str | None = None,
                           label: Label = OWNER_LABEL) -> Reminder:
        """设一条提醒（按主人时区）。"""
        require_aware(at)
        data = await self._dispatch(scope, "agenda.set_reminder", {
            "at": at, "text": text, "matter_id": matter_id}, labels=[label])
        return _reminder(data["item"])

    async def conflicts(self, scope: Scope, start: datetime, end: datetime, *,
                        tight_minutes: int | None = None) -> list[Conflict]:
        """区间内合并日程两两比较；阈值缺省取配置（默认 30 分钟）。"""
        require_aware(start, end)
        found, _ = await self._reader.conflicts(scope, start, end, tight_minutes=tight_minutes)
        return found

    async def today(self, scope: Scope) -> TodaySummary:
        """主人当地今天。"""
        return (await self._reader.today(scope)).to_api()


if TYPE_CHECKING:

    def _conforms(service: AgendaService) -> AgendaApi:
        """静态检查：满足 ``AgendaApi``。"""
        return service


__all__ = ["AgendaService"]
