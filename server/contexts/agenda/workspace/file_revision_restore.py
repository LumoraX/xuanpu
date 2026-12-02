"""把本人历史文件正本恢复为新的不可变版本。"""

from __future__ import annotations

from typing import TYPE_CHECKING, Any

from server.contexts.agenda.workspace.models import validate_data
from server.contexts.agenda.workspace.rules import (
    audit,
    check_version,
    get_item,
    public,
    remember,
    replay,
    request_key,
    touch,
)
from server.kernel.errors import ConflictError, NotFoundError

if TYPE_CHECKING:
    from server.contexts.agenda.workspace.service import WorkspaceService
    from server.kernel.owner.tenancy import Principal


async def restore_file_revision(
    service: WorkspaceService, who: Principal, item_id: str, revision: int, version: int,
    request_id: str,
) -> dict[str, Any]:
    """复用已授权的同文件正本及引用，保留当前名称和关系。"""
    request_key(request_id)
    payload = {"op": "restore_file_revision", "id": item_id, "revision": revision, "version": version}
    async with service._transaction(who, request_id) as state:
        previous = replay(state, request_id, payload)
        if previous is not None:
            return previous
        item = get_item(state, item_id, kind="file", active=True)
        check_version(item, version)
        versions = state.versions.get(item_id, [])
        source = next((value for value in versions if value["revision"] == revision), None)
        if source is None:
            raise NotFoundError("文件版本不存在")
        if len(versions) >= 1000 or sum(len(values) for values in state.versions.values()) >= service.max_versions:
            raise ConflictError("文件历史版本数量已达上限")
        if service._used_bytes(state) + source["size"] > service.quota_bytes:
            raise ConflictError("个人文件空间不足，历史版本和回收站同样计入空间")

        now = service._now()
        restored = {**source, "revision": len(versions) + 1, "created_at": now}
        touch(item, now)
        # 正本不可变且只由本文件历史引用，新版本沿用原来的对象键和已确认引用。
        item["data"] = validate_data("file", {
            **item["data"],
            "current_revision": restored["revision"],
            "size": restored["size"],
            "mime_type": restored["mime_type"],
            "references": restored.get("references", []),
        })
        versions.append(restored)
        result = public(item)
        remember(state, request_id, payload, result)
        audit(state, who.actor, "content_restored", now, item)
        return result
