"""从文件保存的项目关联读取同一批原生待办。"""

from __future__ import annotations

from typing import TYPE_CHECKING, Any

from server.contexts.agenda.workspace.models import MAX_PROJECT_TODO_LISTS
from server.contexts.agenda.workspace.rules import audit, check_version, get_item, public, touch
from server.kernel.errors import ConflictError

if TYPE_CHECKING:
    from collections.abc import Callable

    from server.contexts.agenda.workspace.models import WorkspaceState
    from server.contexts.agenda.workspace.service import WorkspaceService
    from server.kernel.owner.tenancy import Principal

PROJECT_TODO_LISTS_FIELD = "todo_list_matter_ids"


class ProjectTodoLists:
    """项目清单只保存文件和项目的关联，待办状态由原记录提供。"""

    def __init__(self, workspace: WorkspaceService, now: Callable[[], float]) -> None:
        """复用工作台的身份事务及时间。"""
        self._workspace = workspace
        self._now = now

    async def list(self, who: Principal, file_id: str) -> list[dict[str, Any]]:
        """从同一员工快照读取文件清单及其项目待办。"""
        async with self._workspace.transaction(who) as state:
            file = get_item(state, file_id, kind="file", active=True)
            matter_ids = file["data"].get(PROJECT_TODO_LISTS_FIELD, [])
            if not matter_ids:
                return []
            todos: dict[str, list[dict[str, Any]]] = {matter_id: [] for matter_id in matter_ids}
            for item in state.items.values():
                matter_id = item["data"].get("matter_id")
                if item["kind"] == "todo" and item["trashed_at"] is None and matter_id in todos:
                    todos[matter_id].append(item)
            return [_project_view(state, matter_id, todos[matter_id]) for matter_id in matter_ids]

    async def set(
        self, who: Principal, file_id: str, matter_id: str, version: int, *, attached: bool,
    ) -> dict[str, Any]:
        """在本人文件上设置关联，回执丢失后重复同一结果不会再写。"""
        async with self._workspace.transaction(who) as state:
            file = get_item(state, file_id, kind="file", active=True)
            data = file["data"]
            matter_ids = data.get(PROJECT_TODO_LISTS_FIELD, [])
            unchanged = (matter_id in matter_ids) == attached
            # 旧版本只允许读取已达成的结果，任何改变仍需当前版本。
            if unchanged and type(version) is int and 0 < version <= file["version"]:
                return public(file)
            check_version(file, version)
            if attached:
                get_item(state, matter_id, kind="matter", active=True)
                if len(matter_ids) >= MAX_PROJECT_TODO_LISTS:
                    raise ConflictError(f"每个文件最多插入 {MAX_PROJECT_TODO_LISTS} 份项目待办清单")
                data[PROJECT_TODO_LISTS_FIELD] = [*matter_ids, matter_id]
            elif len(matter_ids) == 1:
                del data[PROJECT_TODO_LISTS_FIELD]
            else:
                data[PROJECT_TODO_LISTS_FIELD] = [entry for entry in matter_ids if entry != matter_id]
            now = self._now()
            touch(file, now)
            audit(state, who.actor, "file_todo_list_inserted" if attached else "file_todo_list_removed", now, file)
            return public(file)


def _project_view(
    state: WorkspaceState, matter_id: str, todos: list[dict[str, Any]],
) -> dict[str, Any]:
    """事项回收后保留可移除的条目，活动事项显示最新原生待办。"""
    matter = state.items.get(matter_id)
    if matter is None or matter["kind"] != "matter":
        return {"matter_id": matter_id, "title": None, "available": False, "todos": []}
    available = matter["trashed_at"] is None
    ordered = sorted(todos, key=lambda item: (item["updated_at"], item["id"]), reverse=True) if available else []
    return {
        "matter_id": matter_id,
        "title": matter["data"]["title"],
        "available": available,
        "todos": [public(item) for item in ordered],
    }
