"""收件箱：列出通知、标为已读（L11 设计稿第 4 节的 ``notify.list`` 与 ``notify.mark_read``）。

列表给「更多」的表单、``GET /v2/notifications`` 与 L8 成晨报共用（``state="deferred"``、``since``
取上次晨报以来攒着的）。标已读只改已读标记，并追加 ``notify.NotificationRead``（只列确实从
未读变成已读的），L3 的概览投影据此把它们挪到后面。
"""

from __future__ import annotations

from typing import TYPE_CHECKING, Any, Literal

from server.kernel.events.clock import format_utc
from server.kernel.notify.notifier import NOTIFICATION
from server.kernel.storage.ports import NotFound, VersionConflict

if TYPE_CHECKING:
    from collections.abc import Sequence
    from datetime import datetime

    from server.kernel.scope import Scope
    from server.kernel.storage.ports import Document, Storage

ITEM_FIELDS = ("notification_id", "kind", "urgency", "title", "body", "ref", "state", "reason",
               "read", "merged_count", "at")
"""列表项带的字段。"""
_PAGE = 100
"""标全部已读时每页取多少。"""
_ATTEMPTS = 5
"""标已读遇到并发修改时的最多尝试次数。"""


def item(doc: Document) -> dict[str, Any]:
    """通知文档转列表项。"""
    return {key: doc.body[key] for key in ITEM_FIELDS}


class Inbox:
    """按主人列通知、标已读。"""

    def __init__(self, storage: Storage) -> None:
        """注入存储。"""
        self._storage = storage

    async def list_page(self, scope: Scope, *,
                        state: Literal["delivered", "deferred"] | None = None,
                        since: datetime | None = None, unread: bool | None = None,
                        after: str | None = None, limit: int = 50) -> dict[str, Any]:
        """新的在前；可按状态、起始时间、未读筛选，``after`` 是上一页给的游标。"""
        where: dict[str, Any] = {}
        if state is not None:
            where["state"] = state
        if since is not None:
            where["at"] = {"$gte": format_utc(since)}
        if unread is not None:
            where["read"] = not unread
        page = await self._storage.documents.query(scope, NOTIFICATION, where=where or None,
                                                   order_by="-at", limit=limit, after=after)
        return {"items": [item(doc) for doc in page.items], "next_after": page.next_after}

    async def mark_read(self, scope: Scope,
                        notification_ids: Sequence[str] | None) -> list[str]:
        """标为已读；``None`` 表示全部未读。返回确实从未读变成已读的号（别的主人的号查不到）。"""
        for _ in range(_ATTEMPTS):
            try:
                return await self._mark_once(scope, notification_ids)
            except (VersionConflict, NotFound):
                continue
        raise VersionConflict("通知被同时修改，请重试")

    async def _unread(self, scope: Scope) -> list[str]:
        """这位主人全部未读通知的号。"""
        ids: list[str] = []
        after: str | None = None
        while True:
            page = await self._storage.documents.query(
                scope, NOTIFICATION, where={"read": False}, order_by="at", limit=_PAGE,
                after=after)
            ids.extend(doc.id for doc in page.items)
            if page.next_after is None:
                return ids
            after = page.next_after

    async def _mark_once(self, scope: Scope,
                         notification_ids: Sequence[str] | None) -> list[str]:
        """一次事务：逐条置已读，有改动就追加一条 ``NotificationRead``。"""
        wanted = await self._unread(scope) if notification_ids is None else list(
            dict.fromkeys(notification_ids))
        changed: list[str] = []
        async with self._storage.unit_of_work(scope) as uow:
            label = None
            for nid in wanted:
                doc = await uow.documents.get(scope, NOTIFICATION, nid)
                if doc is None or doc.body["read"]:
                    continue
                await uow.documents.put(scope, NOTIFICATION, nid, {**doc.body, "read": True},
                                        label=doc.label, expected_version=doc.version)
                changed.append(nid)
                label = doc.label
            if label is not None:
                uow.events.append("notify.NotificationRead", {"notification_ids": changed},
                                  label=label)
        return changed


__all__ = ["ITEM_FIELDS", "Inbox", "item"]
