"""按本人时区分页读取原始资料，并安全回到消息或文件版本。"""

from __future__ import annotations

import math
import re
from datetime import date, datetime, time, timedelta
from typing import TYPE_CHECKING, Any
from zoneinfo import ZoneInfo

from server.contexts.agenda.workspace.material_events import MaterialWindow
from server.contexts.agenda.workspace.rules import get_item
from server.kernel.errors import InvalidRequestError, NotFoundError

if TYPE_CHECKING:
    from collections.abc import Callable

    from server.contexts.agenda.workspace.material_events import MaterialCursor, MaterialRow
    from server.contexts.agenda.workspace.models import WorkspaceState
    from server.contexts.agenda.workspace.service import WorkspaceService
    from server.kernel.owner.tenancy import Principal

_CURSOR_ID = re.compile(r"(?:file:[A-Za-z0-9_.:-]+:[0-9]+|message:[0-9]+)")


def pin_message_attachments(
    state: WorkspaceState, attachments: list[str], requested: dict[str, int],
) -> dict[str, int]:
    """在保存原话时固定消息所用文件版本，外部引用保留同一文件标识。"""
    if requested.keys() - set(attachments):
        raise InvalidRequestError("附件版本必须属于本条消息中的文件")
    pinned = {}
    for attachment in attachments:
        item = get_item(state, attachment, kind="file", active=True)
        revision = requested.get(attachment, item["data"]["current_revision"])
        if type(revision) is not int or revision < 0 or revision == 0 and attachment in requested:
            raise InvalidRequestError("附件版本无效")
        if revision and not any(
            saved["revision"] == revision for saved in state.versions.get(attachment, [])
        ):
            raise NotFoundError("附件版本不存在")
        if revision:
            pinned[attachment] = revision
    return pinned


def day_window(
    timezone: str, day: str | None, before: str | None, limit: int, now: float,
) -> tuple[date, MaterialWindow]:
    """将本地日期的两个午夜单独换算，覆盖夏令时切换。"""
    zone = ZoneInfo(timezone)
    try:
        selected = date.fromisoformat(day) if day is not None else datetime.fromtimestamp(now, zone).date()
        start = datetime.combine(selected, time.min, zone).timestamp()
        end = datetime.combine(selected + timedelta(days=1), time.min, zone).timestamp()
    except (OverflowError, ValueError) as exc:
        raise InvalidRequestError("原始资料日期无效") from exc
    cursor: MaterialCursor = (end, "")
    if before is not None:
        raw_at, _, identifier = before.partition(":")
        try:
            at = float(raw_at)
        except ValueError as exc:
            raise InvalidRequestError("原始资料分页位置无效") from exc
        if not math.isfinite(at) or not start <= at < end or _CURSOR_ID.fullmatch(identifier) is None:
            raise InvalidRequestError("原始资料分页位置无效")
        cursor = (at, identifier)
    return selected, MaterialWindow(start, end, cursor, limit)


def message_projection(
    message: dict[str, Any], files: dict[str, dict[str, Any]], *, detail: bool,
) -> dict[str, Any]:
    """只返回原话和仍可打开的附件，不暴露管家路由元数据。"""
    pins = message.get("attachment_revisions", {})
    return {
        "id": f"message:{message['id']}", "kind": "message", "message_id": message["id"],
        "created_at": message["created_at"], "title": "对话输入", "status": "saved",
        "text": message["text"] if detail else message["text"][:260],
        "attachments": [
            {"file_id": file_id, "revision": pins.get(file_id), "title": files[file_id]["data"]["name"]}
            for file_id in dict.fromkeys(message["attachments"]) if file_id in files
        ],
    }


def file_projection(row: MaterialRow) -> dict[str, Any]:
    """原始资料只保存可回查的正本标识和版本。"""
    event, item = row.event, row.record
    return {
        "id": event.id, "kind": event.kind, "created_at": event.created_at,
        "file_id": event.file_id, "revision": event.revision, "title": item["data"]["name"],
        "status": "saved",
    }


class SourceMaterials:
    """读取事务发件箱投影；每次访问仍检查登录员工和正本。"""

    def __init__(self, workspace: WorkspaceService, now: Callable[[], float]) -> None:
        """复用工作台鉴权和时区偏好。"""
        self.workspace, self.now = workspace, now

    async def page(self, who: Principal, *, day: str | None, before: str | None, limit: int) -> dict[str, Any]:
        """按创建时间倒序分页，每个输入保存即见。"""
        if not 1 <= limit <= 100:
            raise InvalidRequestError("原始资料分页数量须为1至100")
        tenant, user = await self.workspace.require_employee(who)
        timezone = (await self.workspace.settings(who))["timezone"]
        selected, window = day_window(timezone, day, before, limit + 1, self.now())
        matches = await self.workspace.store.material_page(tenant, user, window)
        page = matches[:limit]
        attachment_ids = {
            identifier for row in page if row.event.message_id is not None for identifier in row.record["attachments"]
        }
        files = await self.workspace.store.material_attachments(tenant, user, attachment_ids) if attachment_ids else {}
        await self.workspace.require_employee(who)
        # 日期和时间按同一账号时区解释，浏览器时区库版本不同也能正确显示。
        zone = ZoneInfo(timezone)
        return {
            "day": selected.isoformat(), "timezone": timezone,
            "items": [
                (file_projection(row) if row.event.message_id is None else message_projection(row.record, files, detail=False))
                | {"local_time": datetime.fromtimestamp(row.event.created_at, zone).strftime("%H:%M")}
                for row in page
            ],
            "next_before": f"{page[-1].event.created_at}:{page[-1].event.id}" if len(matches) > limit else None,
        }

    async def message(self, who: Principal, message_id: int) -> dict[str, Any]:
        """直接访问完整的原始对话消息，也复查当前附件可见性。"""
        tenant, user = await self.workspace.require_employee(who)
        row = await self.workspace.store.material_message(tenant, user, message_id)
        if row is None:
            raise NotFoundError("对话原文不可用")
        files = await self.workspace.store.material_attachments(tenant, user, set(row["attachments"])) if row["attachments"] else {}
        await self.workspace.require_employee(who)
        return message_projection(row, files, detail=True)
