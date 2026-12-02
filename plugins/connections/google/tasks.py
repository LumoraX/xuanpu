"""Google Tasks：只碰默认列表里只属于主人的待办。"""

from __future__ import annotations

from typing import TYPE_CHECKING, Any
from urllib.parse import quote

from plugins.connections._common.errors import parse_written
from plugins.connections.google.client import GoogleApi
from plugins.connections.google.mapping import todo_from_google
from server.kernel.connectors.sources import OutwardNotAllowed

if TYPE_CHECKING:
    from collections.abc import Callable
    from datetime import datetime

    import httpx

    from plugins.connections._common.grants import GrantSource
    from plugins.connections.google.client import GoogleSession
    from server.kernel.connectors.sources import ExternalTodo, TodoDraft, TodoPatch
    from server.kernel.scope import Scope

TASKS_URL = "https://tasks.googleapis.com/tasks/v1/lists/@default/tasks"


def _due(moment: datetime) -> str:
    """待办的到期时间；要求带时区。"""
    if moment.tzinfo is None:
        raise ValueError("待办时间必须带时区")
    return moment.isoformat()


class GoogleTasks:
    """Google Tasks（实现 ``TodoSource``）。"""

    source_id = "google.todo"
    dedupes_client_id = False
    """Google Tasks 没有幂等创建接口：``client_id`` 不去重，重发要靠过闸的幂等键拦住。"""

    def __init__(self, http: httpx.AsyncClient, grants: GrantSource, *,
                 clock: Callable[[], datetime]) -> None:
        """``http`` 带出口白名单，``grants`` 由宿主注入。"""
        self._api = GoogleApi(http, grants)
        self._clock = clock

    async def list_todos(self, scope: Scope, *, include_done: bool = False) -> list[ExternalTodo]:
        """列出待办；默认不含已完成的。"""
        flag = "true" if include_done else "false"
        items = await self._api.session(scope).pages(TASKS_URL, "items", params={
            "showCompleted": flag, "showHidden": flag, "maxResults": 100})
        return [todo_from_google(i, source_id=self.source_id) for i in items]

    async def create_todo(self, scope: Scope, draft: TodoDraft) -> ExternalTodo:
        """新建；派给别人的 → ``OutwardNotAllowed``。"""
        if not draft.assigned_to_owner_only:
            raise OutwardNotAllowed("第一版不替主人把待办派给别人")
        body: dict[str, Any] = {"title": draft.title}
        if draft.due is not None:
            body["due"] = _due(draft.due)
        if draft.notes is not None:
            body["notes"] = draft.notes
        if draft.done:
            body["status"] = "completed"
        resp = await self._api.request(scope, "POST", TASKS_URL, write=True, body=body)
        return parse_written(lambda: todo_from_google(resp.json(), source_id=self.source_id))

    async def _owned(self, session: GoogleSession, external_id: str) -> str:
        """先读回这条，确认只属于主人；返回它的地址。"""
        url = f"{TASKS_URL}/{quote(external_id, safe='')}"
        item = (await session.request("GET", url)).json()
        if "assignmentInfo" in item:
            raise OutwardNotAllowed("这条待办是别人派的，要主人自己来")
        return url

    async def update_todo(self, scope: Scope, external_id: str, patch: TodoPatch) -> ExternalTodo:
        """改；别人派的 → ``OutwardNotAllowed``；补丁想派给别人也拒。"""
        session = self._api.session(scope)
        url = await self._owned(session, external_id)
        if patch.assigned_to_owner_only is False:
            raise OutwardNotAllowed("第一版不替主人把待办派给别人")
        body: dict[str, Any] = {}
        if patch.title is not None:
            body["title"] = patch.title
        if patch.due is not None:
            body["due"] = _due(patch.due)
        if patch.notes is not None:
            body["notes"] = patch.notes
        if patch.done is not None:
            body["status"] = "completed" if patch.done else "needsAction"
        resp = await session.request("PATCH", url, write=True, body=body)
        return parse_written(lambda: todo_from_google(resp.json(), source_id=self.source_id))

    async def complete_todo(self, scope: Scope, external_id: str) -> ExternalTodo:
        """标为完成（``PATCH status=completed``）。"""
        session = self._api.session(scope)
        url = await self._owned(session, external_id)
        resp = await session.request("PATCH", url, write=True, body={"status": "completed"})
        return parse_written(lambda: todo_from_google(resp.json(), source_id=self.source_id))

    async def delete_todo(self, scope: Scope, external_id: str) -> None:
        """删；别人派的 → ``OutwardNotAllowed``。"""
        session = self._api.session(scope)
        url = await self._owned(session, external_id)
        await session.request("DELETE", url, write=True)
