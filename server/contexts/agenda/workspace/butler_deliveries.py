"""复用员工事务持有整理作业、收据和管家产物的原子提交。"""

from __future__ import annotations

import hashlib
from copy import deepcopy
from typing import TYPE_CHECKING, Any

from server.contexts.agenda.workspace.delivery_models import (
    DELIVERY_MAX_REPORT,
    DELIVERY_ROUTE_PREFIX,
    DELIVERY_SOURCE_KEY,
    DeliveryFileSource,
    DeliveryMessageSource,
    DeliveryRequest,
    delivery_receipt,
    delivery_route_input,
)
from server.contexts.agenda.workspace.file_revision import store_file_revision
from server.contexts.agenda.workspace.file_todos import read_source_anchor
from server.contexts.agenda.workspace.models import validate_data
from server.contexts.agenda.workspace.rules import (
    audit,
    check_relations,
    check_version,
    get_item,
    new_item,
    public,
    remember,
    replay,
    touch,
)
from server.kernel.errors import ConflictError, InvalidRequestError, NotFoundError

if TYPE_CHECKING:
    from collections.abc import Callable

    from server.contexts.agenda.workspace.file_todos import ReadFileObject
    from server.contexts.agenda.workspace.models import WorkspaceState
    from server.contexts.agenda.workspace.service import WorkspaceService
    from server.kernel.owner.tenancy import Principal

_KEY_PREFIX = "route:" + DELIVERY_ROUTE_PREFIX


def _current_source(state: WorkspaceState, source: dict[str, Any]) -> bool:
    """来源移入回收站或对话清空后停止返回来源详情。"""
    if "message_id" in source:
        return bool(source["message_id"] > state.settings.get("_chat_cleared_after_id", 0))
    item = state.items.get(source["file_id"])
    return bool(item and item["kind"] == "file" and item["trashed_at"] is None)


def _file_source(item: dict[str, Any], revision: int) -> dict[str, Any]:
    """受理时固定该版来源的文件属性，后续改归属日不改历史作业。"""
    data = item["data"]
    return {
        "file_id": item["id"], "revision": revision, "title": data["name"],
        "document_date": data["document_date"], "file_created_at": item["created_at"],
    }


def _source_view(state: WorkspaceState, source: dict[str, Any]) -> dict[str, Any]:
    """始终保留来源标识，只展示当前作用域可见的标题与原句。"""
    if _current_source(state, source):
        return {**source, "available": True}
    identifier: dict[str, Any] = {key: source[key] for key in ("file_id", "revision", "message_id") if key in source}
    return {**identifier, "available": False, "title": "来源已不可用"}


def _view(state: WorkspaceState, route: dict[str, Any]) -> dict[str, Any]:
    """输出公开状态，隐藏模型材料、内部指令与认领令牌。"""
    source = deepcopy(route[DELIVERY_SOURCE_KEY])
    source["sources"] = [_source_view(state, entry) for entry in source["sources"]]
    if not all(entry["available"] for entry in source["sources"]):
        source["instructions"] = ""
    if route["state"] != "complete":
        return {**source, "state": "pending" if route["token"] == "queued" else "running",
                "file": None, "trace_id": None, "error": None, "external_evidence": []}
    outcome = route["outcome"]
    delivery = outcome["delivery"]
    item = state.items.get(delivery["artifact_id"])
    return {**source, "state": delivery["state"], "error": delivery["error"],
            "trace_id": outcome["trace_id"], "external_evidence": delivery.get("external_evidence", []),
            "research_status": delivery.get("research_status"),
            "file": public(item) if item is not None and item["trashed_at"] is None else None,
            "trashed_file": public(item) if item is not None and item["trashed_at"] is not None else None}


def _route(state: WorkspaceState, request_id: str) -> dict[str, Any]:
    """仅从本人持久请求读取交付状态。"""
    row: dict[str, Any] | None = state.requests.get(_KEY_PREFIX + request_id, {}).get("result")
    if row is None or DELIVERY_SOURCE_KEY not in row:
        raise NotFoundError("整理作业不存在")
    return row


class ButlerDeliveries:
    """整理只写入隔离的本人产物空间，始终复用正本与版本配额。"""

    def __init__(self, workspace: WorkspaceService, now: Callable[[], float], read_object: ReadFileObject) -> None:
        """注入原有员工作用域、时钟和对象存储。"""
        self.workspace, self.now, self._read_object = workspace, now, read_object

    async def create(self, who: Principal, request: DeliveryRequest, route_input: dict[str, Any]) -> dict[str, Any]:
        """校验已保存来源，再原子登记可恢复作业。"""
        key = _KEY_PREFIX + request.request_id
        payload = {"op": "route", "input": route_input}
        attachments: dict[str, int] = {}
        for source in request.sources:
            if isinstance(source, DeliveryMessageSource):
                row = await self.message(who, source.message_id)
                attachments.update(row.get("attachment_revisions", {}))
        async with self.workspace.transaction(who, key) as state:
            if (previous := replay(state, key, payload)) is not None:
                return _view(state, previous)
            sources = [await self._source(state, source) for source in request.sources]
            included = {(source.get("file_id"), source.get("revision")) for source in sources}
            for file_id, revision in attachments.items():
                if len(sources) >= 8:
                    break
                item = state.items.get(file_id)
                if (file_id, revision) in included or item is None or item["trashed_at"] is not None:
                    continue
                attachment = DeliveryFileSource(file_id=file_id, revision=revision)
                sources.append(await self._source(state, attachment))
            return self._queue(who, state, request, sources, route_input)

    def _queue(
        self, who: Principal, state: WorkspaceState, request: DeliveryRequest,
        sources: list[dict[str, Any]], route_input: dict[str, Any],
    ) -> dict[str, Any]:
        """人工作业与保存后的自动作业共用同一持久化请求。"""
        now = self.now()
        details = {
            "id": request.request_id, "instructions": request.instructions, "sources": sources,
            "created_at": now, "retry_of": request.retry_of,
        }
        route = {
            "state": "claimed", "token": "queued", "lease_until": now, "resumes": -1,
            "butler_input": route_input, DELIVERY_SOURCE_KEY: details,
        }
        remember(state, _KEY_PREFIX + request.request_id, {"op": "route", "input": route_input}, route)
        audit(state, who.actor, "butler_delivery_requested", now, {"kind": "butler_delivery", "id": request.request_id})
        return _view(state, route)

    async def set_automatic(
        self, who: Principal, file_id: str, *, version: int, enabled: bool,
    ) -> dict[str, Any]:
        """主人明确开启后，后续文本版本会自动进入整理队列。"""
        async with self.workspace.transaction(who) as state:
            item = get_item(state, file_id, kind="file", active=True)
            data = item["data"]
            check_version(item, version)
            mime = str(data["mime_type"])
            if (data.get("butler_delivery_id") or data.get("source_url")
                    or not (mime.startswith("text/") or mime == "application/markdown")):
                raise InvalidRequestError("只可对本人编写的文件开启自动整理")
            if enabled == bool(data.get("butler_organize")):
                return public(item)
            if enabled:
                data["butler_organize"] = True
            else:
                data.pop("butler_organize", None)
            touch(item, self.now())
            audit(state, who.actor, "butler_organization_changed", self.now(), item)
            return public(item)

    def enqueue_on_save(self, who: Principal, state: WorkspaceState, item: dict[str, Any]) -> None:
        """正本提交与按次作业在同一事务，恢复器可以在页面关闭后接手。"""
        data = item["data"]
        if not data.get("butler_organize") or not state.settings.get("auto_execute_personal", True):
            return
        revision = data["current_revision"]
        request = DeliveryRequest(
            request_id=f"auto-{item['id']}-{revision}",
            sources=[DeliveryFileSource(file_id=item["id"], revision=revision)],
            instructions="整理要点、待核实的问题和下一步建议。",
        )
        sources = [_file_source(item, revision)]
        self._queue(who, state, request, sources, delivery_route_input(request))

    async def _source(
        self, state: WorkspaceState, source: DeliveryFileSource | DeliveryMessageSource,
    ) -> dict[str, Any]:
        """确定文件的来源版本或会话的位置，选区从服务端原件提取。"""
        if isinstance(source, DeliveryMessageSource):
            item = {"message_id": source.message_id, "title": "对话输入"}
            if not _current_source(state, item):
                raise NotFoundError("对话来源已不可用")
            return item
        file = get_item(state, source.file_id, kind="file", active=True)
        data = file["data"]
        if data.get("butler_delivery_id"):
            raise InvalidRequestError("请从管家产物的原始资料重新整理")
        if not any(row["revision"] == source.revision for row in state.versions.get(source.file_id, [])):
            if source.revision != 0 or not data.get("source_url"):
                raise NotFoundError("来源版本不存在")
        result = _file_source(file, source.revision)
        if source.source_anchor is not None:
            result["source_anchor"] = await read_source_anchor(
                state, source.file_id, source.revision, source.source_anchor, self._read_object,
            )
        return result

    async def message(self, who: Principal, message_id: int) -> dict[str, Any]:
        """精确读取一条本人未清空的私人原话，拒绝受保护和助手消息。"""
        rows = await self.workspace.messages(
            who, after_id=message_id - 1, before_id=message_id + 1, limit=1, private_only=True,
        )
        if not rows or rows[0]["id"] != message_id or rows[0]["role"] != "user":
            raise NotFoundError("对话来源不存在或已不可用")
        return rows[0]

    async def get(self, who: Principal, request_id: str) -> dict[str, Any]:
        """回看本人的作业及当前活动产物。"""
        async with self.workspace.transaction(who, _KEY_PREFIX + request_id) as state:
            return _view(state, _route(state, request_id))

    async def list(
        self, who: Principal, *, source: dict[str, Any] | None, limit: int, before: tuple[float, str] | None,
    ) -> list[dict[str, Any]]:
        """按本人及可选的确切来源列出最近作业。"""
        tenant, user = await self.workspace.require_employee(who)
        async with self.workspace.transaction(who) as state:
            found = await self.workspace.store.delivery_records(
                tenant, user, _KEY_PREFIX, source, limit=limit, before=before,
            )
            return [_view(state, route) for route in found]

    async def cancel(self, who: Principal, request_id: str) -> dict[str, Any]:
        """取消和结果发布共用同一员工锁，已取消时作废工作者令牌。"""
        async with self.workspace.transaction(who, _KEY_PREFIX + request_id) as state:
            row = _route(state, request_id)
            if row["state"] != "complete":
                finish = delivery_receipt(request_id, None, state="cancelled")
                row.update(state="complete", outcome=finish, token="cancelled", lease_until=0)
                audit(state, who.actor, "butler_delivery_cancelled", self.now(), {"id": request_id})
            return _view(state, row)

    async def retry(self, who: Principal, request_id: str) -> DeliveryRequest:
        """失败或取消只能以相同材料发起可重复提交的下一次尝试。"""
        async with self.workspace.transaction(who, _KEY_PREFIX + request_id) as state:
            row = _route(state, request_id)
            if _view(state, row)["state"] not in ("failed", "cancelled"):
                raise ConflictError("只有失败或取消的整理可以重试")
            value = row["butler_input"]["delivery_request"]
            new_id = "retry-" + hashlib.sha256(request_id.encode()).hexdigest()[:40]
            return DeliveryRequest.model_validate({**value, "request_id": new_id, "retry_of": request_id})

    async def publish(
        self, who: Principal, request_id: str, token: str, receipt: dict[str, Any],
    ) -> dict[str, Any]:
        """持久化原件和完成回执，作业取消后即使模型返回也不会写文件。"""
        outcome = deepcopy(receipt)
        detail = outcome["delivery"]
        async with self.workspace.transaction(who, _KEY_PREFIX + request_id) as state:
            row = _route(state, request_id)
            if row["state"] == "complete":
                return dict(row["outcome"])
            if row["token"] != token:
                raise ConflictError("整理作业处理权已变化")
            if detail["state"] == "done":
                try:
                    detail["artifact_id"] = await self._write_report(
                        who, state, row[DELIVERY_SOURCE_KEY], outcome,
                    )
                except (InvalidRequestError, NotFoundError, ConflictError) as exc:
                    outcome = delivery_receipt(request_id, receipt["trace_id"], state="failed", error=exc.message)
            row.update(state="complete", outcome=outcome, lease_until=0)
            audit(state, who.actor, "butler_delivery_completed", self.now(), {"id": request_id})
            return outcome

    async def _write_report(
        self, who: Principal, state: WorkspaceState, job: dict[str, Any], outcome: dict[str, Any],
    ) -> str:
        """写新产物及主对话回执，不回写已编辑的原始资料。"""
        if not all(_current_source(state, source) for source in job["sources"]):
            raise NotFoundError("来源已不可用，无法交付产物")
        if len(state.items) >= 10000:
            raise ConflictError("每人最多保存10000条工作台记录")
        report = outcome["delivery"].pop("content")
        if not report.strip() or len(report) > DELIVERY_MAX_REPORT or "\x00" in report:
            raise InvalidRequestError("整理结果正文无效")
        label = f"整理 · {job['sources'][0]['title'][:70]}"
        occupied = {
            item["data"]["name"].casefold() for item in state.items.values()
            if item["data"].get("butler_delivery_id") and item["trashed_at"] is None
        }
        suffix = 1
        name = label
        while name.casefold() in occupied:
            suffix += 1
            name = f"{label} {suffix}"
        checked = validate_data("file", {"name": name, "butler_delivery_id": job["id"]})
        record = new_item(state, "file", checked, self.now())
        check_relations(state, record)
        data = report.encode("utf-8")
        item = await store_file_revision(
            self.workspace, who, state, record, data, "text/plain", hashlib.sha256(data).hexdigest(), [],
        )
        self._notice(who, state, item["id"], job["id"])
        return str(item["id"])

    def _notice(self, who: Principal, state: WorkspaceState, file_id: str, request_id: str) -> None:
        """给本人主对话追加可直接打开产物的耐久回执。"""
        message = {
            "id": state.next_message_id, "role": "assistant", "created_at": self.now(),
            "text": "材料已整理，打开产物可回查来源。", "request_id": f"delivery:{file_id}",
            "attachments": [file_id], "matter_id": None,
            "metadata": {"butler_delivery_id": request_id},
        }
        state.next_message_id += 1
        state.messages.append(message)
        audit(state, who.actor, "message_saved", self.now(), message)
