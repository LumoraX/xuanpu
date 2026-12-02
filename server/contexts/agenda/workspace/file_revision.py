"""文件正本和不可变版本的员工事务写入。"""

from __future__ import annotations

import secrets
from typing import TYPE_CHECKING, Any

from server.contexts.agenda.workspace.models import validate_data
from server.contexts.agenda.workspace.rules import audit, public
from server.kernel.errors import ConflictError

if TYPE_CHECKING:
    from server.contexts.agenda.workspace.models import WorkspaceState
    from server.contexts.agenda.workspace.service import WorkspaceService
    from server.kernel.owner.tenancy import Principal


async def store_file_revision(
    workspace: WorkspaceService, who: Principal, state: WorkspaceState, item: dict[str, Any],
    content: bytes, mime_type: str, checksum: str, references: list[dict[str, Any]],
) -> dict[str, Any]:
    """由已校验关联的调用方写入正本；版本、配额和留痕同事务提交。"""
    versions = state.versions.setdefault(item["id"], [])
    if sum(len(group) for group in state.versions.values()) >= workspace.max_versions:
        raise ConflictError("个人文件历史版本总数已达上限")
    if len(versions) >= 1000:
        raise ConflictError("单个文件最多保存1000个版本")
    if workspace._used_bytes(state) + len(content) > workspace.quota_bytes:
        raise ConflictError("个人文件空间不足，历史版本和回收站同样计入空间")
    revision = len(versions) + 1
    item["data"] = validate_data("file", {
        **item["data"], "current_revision": revision, "size": len(content),
        "mime_type": mime_type, "references": references,
    })
    key = f"{who.tenant_id}/workspace/{item['id']}/{secrets.token_hex(16)}"
    await workspace.objects.put(key, content, content_type=mime_type)
    versions.append({
        "revision": revision, "size": len(content), "mime_type": mime_type,
        "created_at": workspace._now(), "sha256": checksum, "object_key": key,
        **({"references": references} if references else {}),
    })
    state.items[item["id"]] = item
    audit(state, who.actor, "content_saved", workspace._now(), item)
    return public(item)
