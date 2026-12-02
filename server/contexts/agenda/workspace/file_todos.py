"""将文件上下文内录入的待办写进原有的个人待办事务。"""

from __future__ import annotations

from typing import TYPE_CHECKING, Any

from server.contexts.agenda.workspace.creation import create_in_state
from server.contexts.agenda.workspace.models import validate_data
from server.contexts.agenda.workspace.rules import get_item, public, replay
from server.kernel.errors import ConflictError, InvalidRequestError, NotFoundError

if TYPE_CHECKING:
    from collections.abc import Awaitable, Callable

    from server.contexts.agenda.workspace.models import (
        FileSourceRange,
        FileTodoInput,
        WorkspaceState,
    )
    from server.kernel.owner.tenancy import Principal

    type CheckMemoryReferences = Callable[[Principal, set[str], set[str]], Awaitable[None]]
    type ReadFileObject = Callable[[str], Awaitable[bytes]]

TODO_SOURCE_FIELDS = ("source_file_id", "source_file_revision", "source_anchor")


async def check_todo_people(
    who: Principal, people: set[str], check_memory_refs: CheckMemoryReferences | None,
) -> None:
    """仅允许经档案权威服务验证的新增人物关联。"""
    if not people:
        return
    if check_memory_refs is None:
        raise InvalidRequestError("新增待办人物关联需验证本人档案")
    await check_memory_refs(who, people, set())


async def create_file_todo_in_state(
    state: WorkspaceState,
    who: Principal,
    file_id: str,
    draft: FileTodoInput,
    now: float,
    check_memory_refs: CheckMemoryReferences | None,
    read_object: ReadFileObject,
) -> dict[str, Any]:
    """在同一员工快照校验来源版本并写入原生待办，重复提交复用首次回执。"""
    data = validate_data("todo", draft.model_dump(exclude={"request_id", "source_revision", "source_anchor"}))
    payload = {"op": "file_todo", "file": file_id, "revision": draft.source_revision, "data": data}
    if draft.source_anchor is not None:
        payload["source_anchor"] = draft.source_anchor.model_dump()
    old = replay(state, draft.request_id, payload)
    if old is not None:
        return old
    source = get_item(state, file_id, kind="file", active=True)
    revision = source["data"]["current_revision"]
    if revision < 1:
        raise InvalidRequestError("待办来源需要已保存的文件正文")
    if draft.source_revision is not None and draft.source_revision != revision:
        raise ConflictError("来源文件已更新，请刷新文件后重试")
    await check_todo_people(who, set(draft.person_ids), check_memory_refs)
    source_data = {**data, "source_file_id": file_id, "source_file_revision": revision}
    if draft.source_anchor is not None:
        source_data["source_anchor"] = await read_source_anchor(
            state, file_id, revision, draft.source_anchor, read_object,
        )
    return create_in_state(
        state, who.actor, "todo", source_data, draft.request_id, now, idempotency_payload=payload,
    )


async def read_source_anchor(
    state: WorkspaceState, file_id: str, revision: int, source: FileSourceRange, read_object: ReadFileObject,
) -> dict[str, Any]:
    """从已授权的文件版本读取与写作界面一致的原文，拒绝不完整字符。"""
    chosen = next((row for row in state.versions.get(file_id, []) if row["revision"] == revision), None)
    if chosen is None:
        raise NotFoundError("来源文件版本不存在")
    content = await read_object(str(chosen["object_key"]))
    try:
        # 编辑器按版本保留引用所用的 BOM，同时统一换行为 LF。
        text = content.decode("utf-8" if chosen.get("references") else "utf-8-sig")
    except UnicodeDecodeError as exc:
        raise InvalidRequestError("原文范围仅支持有效的 UTF-8 文本") from exc
    if "\x00" in text:
        raise InvalidRequestError("原文范围仅支持文本文件")
    text = text.replace("\r\n", "\n").replace("\r", "\n")
    encoded = text.encode("utf-16-le")
    if source.end * 2 > len(encoded):
        raise InvalidRequestError("原文范围超出文件正文")
    try:
        quote = encoded[source.start * 2 : source.end * 2].decode("utf-16-le")
    except UnicodeDecodeError as exc:
        raise InvalidRequestError("原文范围须落在完整字符之间") from exc
    # 只有源版本中唯一的选区才可以在新版尝试按同文定位。
    return {**source.model_dump(), "quote": quote, "origin_unique": text.find(quote) == text.rfind(quote)}


def list_file_todos(state: WorkspaceState, file_id: str) -> list[dict[str, Any]]:
    """保留创建顺序，返回同一个文件来源下未回收的待办及最新状态。"""
    get_item(state, file_id, kind="file", active=True)
    items = (
        item for item in state.items.values()
        if item["kind"] == "todo" and item["trashed_at"] is None
        and item["data"].get("source_file_id") == file_id
    )
    return [public(item) for item in sorted(items, key=lambda item: (item["created_at"], item["id"]))]
