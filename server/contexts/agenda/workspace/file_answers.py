"""在原有的持久请求中保存本人文件的选区提问及回执。"""

from __future__ import annotations

from copy import deepcopy
from typing import TYPE_CHECKING, Any

from pydantic import ValidationError

from server.contexts.agenda.workspace.file_todos import read_source_anchor
from server.contexts.agenda.workspace.models import FileSourceRange
from server.contexts.agenda.workspace.rules import audit, get_item, remember, replay, request_key
from server.kernel.errors import ConflictError, InvalidRequestError, NotFoundError

if TYPE_CHECKING:
    from collections.abc import Callable

    from server.contexts.agenda.workspace.file_todos import ReadFileObject
    from server.contexts.agenda.workspace.service import WorkspaceService
    from server.kernel.owner.tenancy import Principal

FILE_ANSWER_ROUTE_PREFIX = "butler-file-answer:"
FILE_ANSWER_REQUEST_PREFIX = "route:" + FILE_ANSWER_ROUTE_PREFIX


def _view(route: dict[str, Any]) -> dict[str, Any]:
    """只读取用户可见来源和结果，隐藏认领令牌及内部输入。"""
    source = deepcopy(route["file_answer_source"])
    result = {**source, "state": "pending", "answer": None, "error": None}
    if route["state"] == "complete":
        outcome = route["outcome"]["file_answer"]
        if outcome["state"] == "done" and isinstance(outcome.get("answer"), str):
            result.update(state="done", answer=outcome["answer"])
        elif outcome["state"] == "failed" and isinstance(outcome.get("error"), str):
            result.update(state="failed", error=outcome["error"])
        else:
            raise RuntimeError("文件问答回执格式无效")
    return result


class FileAnswerService:
    """文件问答只写其本人回执，沿用管家的租约和完成事务。"""

    def __init__(self, workspace: WorkspaceService, now: Callable[[], float], read_object: ReadFileObject) -> None:
        """复用工作台身份、文件版本、对象读取与时钟。"""
        self._workspace = workspace
        self._now = now
        self._read_object = read_object

    async def create(
        self, who: Principal, file_id: str, request_id: str, question: str,
        revision: int, start: int, end: int, *, route_input: dict[str, Any],
    ) -> dict[str, Any]:
        """从指定版本提取选区，原子创建待运行回执，重复输入复用同一回执。"""
        key = request_key(FILE_ANSWER_REQUEST_PREFIX + request_key(request_id))
        if not question.strip() or len(question) > 2000:
            raise InvalidRequestError("问题须为 1 至 2000 字的非空文本")
        if type(revision) is not int or revision < 1:
            raise InvalidRequestError("文件版本须为正整数")
        try:
            selected = FileSourceRange(start=start, end=end)
        except ValidationError as exc:
            raise InvalidRequestError("文件问答选区范围无效") from exc
        payload = {"op": "route", "input": route_input}
        async with self._workspace.transaction(who, key) as state:
            get_item(state, file_id, kind="file", active=True)
            previous = replay(state, key, payload)
            if previous is not None:
                self._check_repeat(previous, file_id, question, revision, selected)
                return _view(previous)
            quote = await read_source_anchor(
                state, file_id, revision, selected, self._read_object,
            )
            if not quote["quote"].strip():
                raise InvalidRequestError("选区须包含原文文字")
            now = self._now()
            source = {
                "id": request_id, "file_id": file_id, "question": question,
                "source_revision": revision, "source_anchor": quote, "created_at": now,
            }
            # 已到期的初始认领可立即派工，进程退出后也能由既有过期恢复接手。
            route = {
                "state": "claimed", "token": "queued", "lease_until": now, "resumes": -1,
                "butler_input": route_input, "file_answer_source": source,
            }
            remember(state, key, payload, route)
            audit(state, who.actor, "file_answer_requested", now, {
                "kind": "file_answer", "id": request_id, "version": revision,
            })
            return _view(route)

    @staticmethod
    def _check_repeat(
        route: dict[str, Any], file_id: str, question: str, revision: int, selected: FileSourceRange,
    ) -> None:
        """重试保持同一选区和版本，拒绝拿同一标识改绑来源。"""
        source = route.get("file_answer_source")
        if (source is None or source["file_id"] != file_id or source["question"] != question
                or source["source_revision"] != revision or source["source_anchor"]["start"] != selected.start
                or source["source_anchor"]["end"] != selected.end):
            raise ConflictError("request_id 已用于其他文件问答或选区")

    async def get(self, who: Principal, file_id: str, request_id: str) -> dict[str, Any]:
        """只按本人、文件和请求标识查已接受的选区问题。"""
        key = request_key(FILE_ANSWER_REQUEST_PREFIX + request_key(request_id))
        async with self._workspace.transaction(who, key) as state:
            get_item(state, file_id, kind="file", active=True)
            route = state.requests.get(key, {}).get("result")
            if route is None or route.get("file_answer_source", {}).get("file_id") != file_id:
                raise NotFoundError("文件问答不存在")
            return _view(route)

    async def list(self, who: Principal, file_id: str) -> list[dict[str, Any]]:
        """列表只读取同一员工的当前文件问题，保持可预测的顺序。"""
        tenant, user = await self._workspace.require_employee(who)
        async with self._workspace.transaction(who) as state:
            get_item(state, file_id, kind="file", active=True)
            rows = await self._workspace.store.file_answer_records(tenant, user, file_id, FILE_ANSWER_REQUEST_PREFIX)
            return sorted((_view(route) for route in rows), key=lambda item: (item["created_at"], item["id"]))
