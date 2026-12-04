"""概览：今天、等我、在办、通知四块各取各的；某块取不到时给空列表并列进 ``unavailable``。"""

from __future__ import annotations

import logging
from typing import TYPE_CHECKING, Any

from server.contexts.steward.commission.api import blocker_needs_owner

if TYPE_CHECKING:
    from collections.abc import Awaitable, Callable
    from datetime import datetime

    from server.contexts.agenda.api import AgendaApi
    from server.contexts.experience.overview.notifications import NotificationProjection
    from server.contexts.governance.api import GovernanceApi
    from server.contexts.steward.commission.api import CommissionApi
    from server.kernel.scope import Scope

logger = logging.getLogger(__name__)

BLOCKS = ("today", "waiting", "in_progress", "notifications")
"""概览的四块，顺序固定。"""
TITLE_MAX = 80
"""项标题的字数上限。"""


def short(text: str) -> str:
    """标题去掉换行并截到上限。"""
    flat = " ".join(text.split())
    return flat if len(flat) <= TITLE_MAX else flat[: TITLE_MAX - 1] + "…"


def _item(kind: str, ref: str | None, title: str, due_at: datetime | None = None) -> dict[str, Any]:
    """造一个概览项；没有 ``due_at`` 就不带这个键。"""
    item: dict[str, Any] = {"id": f"{kind}:{ref}", "kind": kind, "title": short(title),
                            "ref": ref}
    if due_at is not None:
        item["due_at"] = due_at.isoformat()
    return item


class OverviewService:
    """概览服务：四块互不拖累。"""

    def __init__(self, *, agenda: Callable[[], AgendaApi],
                 governance: Callable[[], GovernanceApi],
                 commissions: Callable[[], CommissionApi],
                 notifications: NotificationProjection | None,
                 notifications_limit: int = 20) -> None:
        """注入各来源的取用函数；没有通知投影时通知块算取不到。"""
        self._agenda = agenda
        self._governance = governance
        self._commissions = commissions
        self._notifications = notifications
        self._limit = notifications_limit

    async def overview(self, scope: Scope) -> dict[str, Any]:
        """四块概览；``unavailable`` 为空时不出现。"""
        fetchers: dict[str, Callable[[], Awaitable[list[dict[str, Any]]]]] = {
            "today": lambda: self._today(scope),
            "waiting": lambda: self._waiting(scope),
            "in_progress": lambda: self._in_progress(scope),
            "notifications": lambda: self._notified(scope),
        }
        result: dict[str, Any] = {}
        unavailable: list[str] = []
        for name in BLOCKS:
            try:
                result[name] = await fetchers[name]()
            except Exception as exc:  # 单块失败隔离：只记块名与异常类名，不记内容
                logger.error("概览块取不到 block=%s error=%s", name, type(exc).__name__)
                result[name] = []
                unavailable.append(name)
        if unavailable:
            result["unavailable"] = unavailable
        return result

    async def _today(self, scope: Scope) -> list[dict[str, Any]]:
        """今天：日程、提醒、到期待办、到期承诺。"""
        today = await self._agenda().today(scope)
        items = [_item("event", e.id, e.title, e.start) for e in today.events]
        items += [_item("reminder", r.id, r.text, r.at) for r in today.reminders]
        items += [_item("todo", t.id, t.title, t.due) for t in today.todos_due]
        items += [_item("commitment", c.id, c.title, c.due_at) for c in today.commitments_due]
        return items

    async def _waiting(self, scope: Scope) -> list[dict[str, Any]]:
        """等我：待定决定，加卡住且要主人补信息的委托。"""
        # 到点由管家按说好的办的，「等我」的期限是 wait_until；一直等的仍按提出的时刻
        items = [_item("decision", d.decision_id, d.summary, d.wait_until or d.created_at)
                 for d in await self._governance().pending_decisions(scope)]
        for c in await self._commissions().open_commissions(scope):
            if c.state == "blocked" and c.blocker is not None and blocker_needs_owner(c.blocker):
                items.append(_item("commission_blocked", c.id,
                                   f"{c.brief}：{c.blocker.needs_from_owner}"))
        return items

    async def _in_progress(self, scope: Scope) -> list[dict[str, Any]]:
        """在办：其余未关的委托；``due_at`` 取最近一步的预计完成时间。"""
        items = []
        for c in await self._commissions().open_commissions(scope):
            if c.state == "blocked" and c.blocker is not None and blocker_needs_owner(c.blocker):
                continue
            due = c.last_step.expect_by if c.last_step is not None else None
            items.append(_item("commission", c.id, c.brief, due))
        return items

    async def _notified(self, scope: Scope) -> list[dict[str, Any]]:
        """通知：取投影里最近的；没有投影当取不到。"""
        if self._notifications is None:
            raise RuntimeError("通知投影未接入")
        return await self._notifications.latest(scope, limit=self._limit)
