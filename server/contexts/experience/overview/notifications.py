"""通知投影：把 ``notify.*`` 事件折成每位主人名下的通知文档，供概览取最近若干条。

通知文档沿用 Posted 事件的数据标签（标题可能来自外来内容，不能洗成 owner）；文档里的 ``at`` 存成
定宽 UTC 字符串（``server.kernel.events.clock``），按字符串排序即按时间排序。概览项的 ``due_at``
就是通知的发出（或最近一次合并）时间。
"""

from __future__ import annotations

import logging
from datetime import datetime
from typing import TYPE_CHECKING, Any

from server.contexts.experience.overview.service import short
from server.kernel.events.clock import format_utc
from server.kernel.storage.ports import VersionConflict

if TYPE_CHECKING:
    from collections.abc import Callable

    from server.kernel.events.envelope import EventEnvelope
    from server.kernel.scope import Label, Scope, ScopeIssuer
    from server.kernel.storage.ports import Storage

logger = logging.getLogger(__name__)

NOTIFY_TYPES = ("notify.NotificationPosted", "notify.NotificationMerged",
                "notify.NotificationRead")
"""投影订阅的事件类型。"""
NOTIFICATIONS_HANDLER = "experience.notifications"
"""投影在分发器里的处理器名，也是写文档时的执行者。"""
COLLECTION = "experience.notification"
"""通知文档的集合名。"""
_PAGE = 100
"""读通知文档的每页条数上限。"""


def _iso(value: Any) -> str:
    """把 payload 里的时间（datetime 或 ISO 字符串）统一成定宽 UTC 字符串。"""
    at = value if isinstance(value, datetime) else datetime.fromisoformat(str(value))
    return format_utc(at)


class NotificationProjection:
    """通知投影：``__call__`` 当分发器处理器，``latest`` 给概览读。"""

    def __init__(self, storage: Callable[[], Storage],
                 issuer: Callable[[], ScopeIssuer]) -> None:
        """注入存储与作用域签发的取用函数。"""
        self._storage = storage
        self._issuer = issuer

    async def __call__(self, envelope: EventEnvelope) -> None:
        """按事件类型折进通知文档；只读用到的 payload 键。"""
        scope = await self._issuer().system(envelope.owner_id, actor_id=NOTIFICATIONS_HANDLER)
        payload = envelope.payload
        if envelope.type == "notify.NotificationPosted":
            await self._posted(scope, payload, envelope.label)
        elif envelope.type == "notify.NotificationMerged":
            await self._merged(scope, payload)
        elif envelope.type == "notify.NotificationRead":
            await self._read(scope, payload)

    async def _posted(self, scope: Scope, payload: dict[str, Any], label: Label) -> None:
        """新通知：沿用事件的数据标签；已存在就不动（重送幂等）。"""
        body = {"notification_id": payload["notification_id"], "kind": payload["kind"],
                "title": payload["title"], "ref": payload["ref"], "at": _iso(payload["at"]),
                "read": False, "merged_count": 0}
        try:
            async with self._storage().unit_of_work(scope) as uow:
                await uow.documents.put(scope, COLLECTION, body["notification_id"], body,
                                        label=label, expected_version=None)
        except VersionConflict:
            logger.debug("通知已存在，重送忽略")

    async def _update(self, scope: Scope, notification_id: str,
                      changes: dict[str, Any]) -> None:
        """改一条已有通知；没有这条就跳过。"""
        storage = self._storage()
        doc = await storage.documents.get(scope, COLLECTION, notification_id)
        if doc is None:
            logger.debug("通知不存在，更新跳过")
            return
        async with storage.unit_of_work(scope) as uow:
            await uow.documents.put(scope, COLLECTION, notification_id,
                                    {**doc.body, **changes}, label=doc.label,
                                    expected_version=doc.version)

    async def _merged(self, scope: Scope, payload: dict[str, Any]) -> None:
        """合并：更新条数与时间。"""
        await self._update(scope, payload["notification_id"],
                           {"merged_count": payload["merged_count"], "at": _iso(payload["at"])})

    async def _read(self, scope: Scope, payload: dict[str, Any]) -> None:
        """已读：逐个置已读。"""
        for notification_id in payload["notification_ids"]:
            await self._update(scope, notification_id, {"read": True})

    async def latest(self, scope: Scope, *, limit: int = 20) -> list[dict[str, Any]]:
        """最近的通知项：未读在前，各自按 ``at`` 新的在前，最多 ``limit`` 条。"""
        docs = self._storage().documents
        out: list[dict[str, Any]] = []
        for read in (False, True):
            if len(out) >= limit:
                break
            page = await docs.query(scope, COLLECTION, where={"read": read}, order_by="-at",
                                    limit=min(limit - len(out), _PAGE))
            out.extend(_item(d.body) for d in page.items)
        return out


def _item(body: dict[str, Any]) -> dict[str, Any]:
    """通知文档转概览项。"""
    return {"id": f"notification:{body['notification_id']}", "kind": "notification",
            "title": short(body["title"]), "due_at": body["at"], "ref": body["ref"]}
