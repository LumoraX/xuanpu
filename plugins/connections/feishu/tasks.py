"""飞书任务 v2：只碰「分配给我」里只属于主人的任务。"""

from __future__ import annotations

import hashlib
from typing import TYPE_CHECKING, Any
from urllib.parse import quote

from plugins.connections._common.errors import parse_written
from plugins.connections.feishu.client import FeishuApi
from plugins.connections.feishu.mapping import todo_from_feishu
from server.kernel.connectors.sources import OutwardNotAllowed

if TYPE_CHECKING:
    from collections.abc import Callable, Sequence
    from datetime import datetime

    import httpx

    from plugins.connections._common.grants import GrantSource
    from plugins.connections.feishu.client import FeishuSession
    from server.kernel.connectors.sources import ExternalTodo, TodoDraft, TodoPatch
    from server.kernel.scope import Scope

TASKS = "/task/v2/tasks"
_OPEN_ID = {"user_id_type": "open_id"}


def _millis(moment: datetime) -> str:
    """任务的时间戳（毫秒、字符串）；要求带时区。"""
    if moment.tzinfo is None:
        raise ValueError("待办时间必须带时区")
    return str(int(moment.timestamp() * 1000))


def _due(moment: datetime) -> dict[str, Any]:
    """任务的到期字段。"""
    return {"timestamp": _millis(moment), "is_all_day": False}


class FeishuTasks:
    """飞书任务（实现 ``TodoSource``）。"""

    source_id = "feishu.todo"
    dedupes_client_id = True
    """给了 ``client_id`` 时带 ``client_token``，重发由飞书去重。"""

    def __init__(self, http: httpx.AsyncClient, grants: GrantSource, *,
                 clock: Callable[[], datetime]) -> None:
        """``clock`` 给「完成」写入的完成时间。"""
        self._api = FeishuApi(http, grants)
        self._clock = clock

    async def list_todos(self, scope: Scope, *, include_done: bool = False) -> list[ExternalTodo]:
        """列出「分配给我」的任务；默认不含已完成的。"""
        session = self._api.session(scope)
        grant = await session.grant()
        params: dict[str, str | int] = {"type": "my_tasks", "page_size": 50, **_OPEN_ID}
        if not include_done:
            params["completed"] = "false"
        items = await session.pages(TASKS, "items", params=params)
        return [todo_from_feishu(i, source_id=self.source_id, owner_ids=grant.owner_ids)
                for i in items]

    async def create_todo(self, scope: Scope, draft: TodoDraft) -> ExternalTodo:
        """新建；派给别人的 → ``OutwardNotAllowed``。成员只填主人（assignee），不填关注人。"""
        if not draft.assigned_to_owner_only:
            raise OutwardNotAllowed("第一版不替主人把待办派给别人")
        session = self._api.session(scope)
        grant = await session.grant()
        body: dict[str, Any] = {
            "summary": draft.title,
            "members": [{"id": grant.owner_ids[0], "type": "user", "role": "assignee"}]}
        if draft.due is not None:
            body["due"] = _due(draft.due)
        if draft.notes is not None:
            body["description"] = draft.notes
        if draft.client_id is not None:
            # client_token 限 10 到 100 个字符；sha256 十六进制恒为 64 位
            body["client_token"] = hashlib.sha256(draft.client_id.encode()).hexdigest()
        if draft.done:
            body["completed_at"] = _millis(self._clock())
        data = await session.request("POST", TASKS, write=True, params=_OPEN_ID, body=body)
        return parse_written(lambda: todo_from_feishu(
            data["task"], source_id=self.source_id, owner_ids=grant.owner_ids))

    async def _owned(self, session: FeishuSession, external_id: str) -> tuple[str, Sequence[str]]:
        """先读回这条，确认成员都是主人；返回它的路径与主人身份。"""
        grant = await session.grant()
        path = f"{TASKS}/{quote(external_id, safe='')}"
        item = (await session.request("GET", path, params=_OPEN_ID))["task"]
        if not todo_from_feishu(item, source_id=self.source_id,
                                owner_ids=grant.owner_ids).assigned_to_owner_only:
            raise OutwardNotAllowed("这条待办有别人参与，要主人自己来")
        return path, grant.owner_ids

    async def _patch(self, session: FeishuSession, path: str, owner_ids: Sequence[str],
                     fields: dict[str, Any]) -> ExternalTodo:
        """``PATCH`` 一组字段（飞书要同时给出 ``update_fields``）。"""
        data = await session.request(
            "PATCH", path, write=True, params=_OPEN_ID,
            body={"task": fields, "update_fields": list(fields)})
        return parse_written(lambda: todo_from_feishu(
            data["task"], source_id=self.source_id, owner_ids=owner_ids))

    async def update_todo(self, scope: Scope, external_id: str, patch: TodoPatch) -> ExternalTodo:
        """改；有别人参与的 → ``OutwardNotAllowed``；补丁想派给别人也拒。"""
        session = self._api.session(scope)
        path, owner_ids = await self._owned(session, external_id)
        if patch.assigned_to_owner_only is False:
            raise OutwardNotAllowed("第一版不替主人把待办派给别人")
        fields: dict[str, Any] = {}
        if patch.title is not None:
            fields["summary"] = patch.title
        if patch.notes is not None:
            fields["description"] = patch.notes
        if patch.due is not None:
            fields["due"] = _due(patch.due)
        if patch.done is not None:
            fields["completed_at"] = _millis(self._clock()) if patch.done else "0"
        return await self._patch(session, path, owner_ids, fields)

    async def complete_todo(self, scope: Scope, external_id: str) -> ExternalTodo:
        """标为完成（``PATCH completed_at``）。"""
        session = self._api.session(scope)
        path, owner_ids = await self._owned(session, external_id)
        return await self._patch(session, path, owner_ids,
                                 {"completed_at": _millis(self._clock())})

    async def delete_todo(self, scope: Scope, external_id: str) -> None:
        """删；有别人参与的 → ``OutwardNotAllowed``。"""
        session = self._api.session(scope)
        path, _ = await self._owned(session, external_id)
        await session.request("DELETE", path, write=True)
