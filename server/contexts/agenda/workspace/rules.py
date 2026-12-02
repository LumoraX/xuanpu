"""工作台事务内的不变量、关联与回收规则。"""

from __future__ import annotations

import secrets
from copy import deepcopy
from datetime import datetime
from typing import Any
from zoneinfo import ZoneInfo

from server.contexts.agenda.workspace.models import WorkspaceState, fingerprint, validate_data
from server.kernel.errors import ConflictError, InvalidRequestError, NotFoundError

_FILE_NODES = ("folder", "file")
_FILE_ORDER = "file_order"


def public(item: dict[str, Any]) -> dict[str, Any]:
    """外部响应不泄露回收批次或存储位置。"""
    return deepcopy({k: v for k, v in item.items() if not k.startswith("_")})


def get_item(
    state: WorkspaceState, item_id: str, *, kind: str | tuple[str, ...] | None = None,
    active: bool = False,
) -> dict[str, Any]:
    """仅从当前员工快照查记录，拒绝错类型或回收状态。"""
    item = state.items.get(item_id)
    kinds = (kind,) if isinstance(kind, str) else kind
    if item is None or (kinds is not None and item["kind"] not in kinds):
        raise NotFoundError("工作台记录不存在")
    if active and item["trashed_at"] is not None:
        raise ConflictError("记录已在回收站，请先恢复")
    return item


def check_version(item: dict[str, Any], version: int) -> None:
    """所有改变状态的请求都要求明确的当前版本。"""
    if type(version) is not int or version < 1:
        raise InvalidRequestError("version 必须为正整数")
    if item["version"] != version:
        raise ConflictError("记录版本已变化，请刷新后重试")


def check_relations(state: WorkspaceState, item: dict[str, Any]) -> None:
    """同属本人、活动引用、文件层级无环和同级名称唯一。"""
    data = item["data"]
    matter_id = data.get("matter_id")
    if matter_id is not None:
        get_item(state, matter_id, kind="matter", active=True)
    if item["kind"] not in _FILE_NODES:
        return
    parent = data.get("parent_id")
    delivery = bool(data.get("butler_delivery_id"))
    if delivery and parent is not None:
        raise ConflictError("管家产物的归属由管家管理")
    visited = {item["id"]}
    while parent is not None:
        if parent in visited:
            raise ConflictError("文件不能置于自身或其后代之下")
        visited.add(parent)
        parent_data = get_item(state, parent, kind=_FILE_NODES, active=True)["data"]
        if parent_data.get("butler_delivery_id"):
            raise ConflictError("管家产物的归属由管家管理")
        parent = parent_data["parent_id"]
    for other in state.items.values():
        if (
            other["id"] != item["id"]
            and other["kind"] in _FILE_NODES
            and other["trashed_at"] is None
            and bool(other["data"].get("butler_delivery_id")) == delivery
            and other["data"]["parent_id"] == data["parent_id"]
            and other["data"]["name"].casefold() == data["name"].casefold()
        ):
            raise ConflictError("同一目录已有同名文件或文件夹")


def _file_sibling_order(item: dict[str, Any]) -> tuple[float, bytes, str]:
    """使用已存序号；无序号时按小写名称的 UTF-16 顺序与浏览器对齐。"""
    return (
        item.get(_FILE_ORDER, float("inf")),
        item["data"]["name"].lower().encode("utf-16-be", errors="surrogatepass"),
        item["id"],
    )


def place_workspace_file(
    state: WorkspaceState, item: dict[str, Any], parent_id: str | None,
    before_id: str | None, now: float,
) -> list[dict[str, Any]]:
    """在本人文件树中原子移动节点，返回目标分支的最新同级顺序。"""
    if item["data"].get("butler_delivery_id"):
        raise ConflictError("管家产物的归属由管家管理")
    if before_id is not None:
        anchor = get_item(state, before_id, kind=_FILE_NODES, active=True)
        if (anchor["id"] == item["id"] or anchor["data"]["parent_id"] != parent_id
                or anchor["data"].get("butler_delivery_id")):
            raise ConflictError("插入位置需指向目标层级的另一份文件")
    apply_todo_change(state, item, {"parent_id": parent_id}, now)
    siblings = sorted(
        (candidate for candidate in state.items.values()
         if candidate["id"] != item["id"] and candidate["kind"] in _FILE_NODES
         and not candidate["data"].get("butler_delivery_id")
         and candidate["trashed_at"] is None and candidate["data"]["parent_id"] == parent_id),
        key=_file_sibling_order,
    )
    position = next(
        (index for index, sibling in enumerate(siblings) if sibling["id"] == before_id),
        len(siblings),
    )
    siblings.insert(position, item)
    # 其余同级节点仅重新编号，内容版本保持可编辑状态。
    for rank, sibling in enumerate(siblings, start=1):
        sibling[_FILE_ORDER] = rank
    return siblings


def request_key(value: str) -> str:
    """创建和内容替换的幂等键必须显式提供。"""
    if not isinstance(value, str) or not value.strip() or len(value) > 128:
        raise InvalidRequestError("request_id 必须为1至128字的非空字符串")
    return value


def replay(state: WorkspaceState, request_id: str, payload: Any) -> dict[str, Any] | None:
    """重复请求只返回原响应，不重复执行或记审计。"""
    old = state.requests.get(request_id)
    if old is None:
        return None
    if old["fingerprint"] != fingerprint(payload):
        raise ConflictError("request_id 已用于其他操作或内容")
    return dict(deepcopy(old["result"]))


def remember(state: WorkspaceState, request_id: str, payload: Any, result: dict[str, Any]) -> None:
    """幂等指纹与原响应同事务持久化。"""
    state.requests[request_id] = {"fingerprint": fingerprint(payload), "result": deepcopy(result)}


def new_item(state: WorkspaceState, kind: str, data: dict[str, Any], now: float) -> dict[str, Any]:
    """生成记录标识，并以创建当时的本人日历日期初始化文件属性。"""
    if kind == "file" and "document_date" not in data:
        zone = ZoneInfo(state.settings["timezone"])
        # 复制输入，保持旧客户端重试的请求指纹与接收时间无关。
        data = {**data, "document_date": datetime.fromtimestamp(now, zone).date().isoformat()}
    item: dict[str, Any] = {
        "id": "ws_" + secrets.token_hex(16),
        "kind": kind,
        "data": data,
        "version": 1,
        "created_at": now,
        "updated_at": now,
        "trashed_at": None,
    }
    if kind == "todo":
        item.update(generation=1, last_progress_at=now, progress_unknown=False)
    return item


def audit(state: WorkspaceState, actor: str, action: str, now: float, item: dict[str, Any]) -> None:
    """只记录标识、类型和版本，不记录正文、名字或内容。"""
    state.audits.append(
        {
            "actor": actor,
            "kind": "workspace." + action,
            "at": now,
            "data": {k: item[k] for k in ("id", "kind", "version") if k in item},
        }
    )


def touch(item: dict[str, Any], now: float) -> None:
    """版本与更新时间始终一起前进。"""
    item["version"] += 1
    item["updated_at"] = now


def _active_subtree(state: WorkspaceState, root: dict[str, Any]) -> list[dict[str, Any]]:
    """在当前快照中遍历根和活动子文件，跳过先前移入回收站的分支。"""
    if root["kind"] not in _FILE_NODES:
        return [root]
    children: dict[str, list[dict[str, Any]]] = {}
    for item in state.items.values():
        parent = item["data"].get("parent_id")
        if parent is not None and item["kind"] in _FILE_NODES and item["trashed_at"] is None:
            children.setdefault(parent, []).append(item)
    members = [root]
    seen = {root["id"]}
    for item in members:
        for child in children.get(item["id"], []):
            if child["id"] not in seen:
                members.append(child)
                seen.add(child["id"])
    return members


def _restore_batch(state: WorkspaceState, item: dict[str, Any]) -> list[dict[str, Any]]:
    """先恢复整批成员的活动状态，再校验它们之间的父子关联。"""
    if item["trashed_at"] is None:
        raise ConflictError("记录没有在回收站")
    batch = item.get("_trash_batch")
    if item["id"] != batch:
        raise ConflictError("请先恢复同批移入回收站的上级文件")
    members = [record for record in state.items.values() if record.get("_trash_batch") == batch]
    for record in members:
        record["trashed_at"] = None
        record.pop("_trash_batch", None)
    for record in members:
        check_relations(state, record)
    return members


def recycle(
    state: WorkspaceState, item: dict[str, Any], restoring: bool, now: float
) -> list[dict[str, Any]]:
    """文件及活动子文件整批回收或恢复，已回收子项保留原批次。"""
    if restoring:
        members = _restore_batch(state, item)
    else:
        if item["trashed_at"] is not None:
            raise ConflictError("记录已在回收站")
        if item["kind"] == "matter" and any(
            v["data"].get("matter_id") == item["id"] for v in state.items.values()
        ):
            raise ConflictError("事项仍有关联记录，请先解除关联（包括回收站记录）")
        members = _active_subtree(state, item)
        for record in members:
            record["trashed_at"] = now
            record["_trash_batch"] = item["id"]
    for record in members:
        if record["kind"] == "todo":
            ensure_todo_progress(record)
            record["generation"] += 1
            if restoring:
                record["progress_unknown"] = True
            close_proactive(state, record["id"], now)
        touch(record, now)
    return members


def ensure_todo_progress(item: dict[str, Any]) -> None:
    """旧待办只以创建时间回填，保留进展未知以供核实。"""
    if item["kind"] == "todo":
        item.setdefault("generation", 1)
        item.setdefault("last_progress_at", item["created_at"])
        item.setdefault("progress_unknown", True)


def close_proactive(state: WorkspaceState, item_id: str, now: float) -> None:
    """关闭该待办所有活动关注记录，保留通知历史。"""
    for records in (state.checks, state.followups):
        for record in records.values():
            if record.get("item_id") == item_id and record.get("status") not in (
                "resolved",
                "dismissed",
            ):
                record.update(
                    status="resolved",
                    handled_at=now,
                    updated_at=now,
                    lease_until=0,
                    claim_token=None,
                )
                if "version" in record:
                    record["version"] += 1
                if record.get("reminder_id"):
                    state.pending_reminder_cancellations.append(record["reminder_id"])


def apply_todo_change(
    state: WorkspaceState,
    item: dict[str, Any],
    data: dict[str, Any],
    now: float,
    *,
    progress: bool = False,
) -> None:
    """协调工作区字段、业务进展代际与旧关注；调用者负责授权和版本检查。"""
    checked = validate_data(item["kind"], {**item["data"], **data})
    if item["kind"] in _FILE_NODES and checked["parent_id"] != item["data"]["parent_id"]:
        item.pop(_FILE_ORDER, None)
    if item["kind"] == "todo":
        ensure_todo_progress(item)
        changed = progress or any(
            checked[key] != item["data"].get(key) for key in ("due_at", "status")
        )
        if changed:
            item["generation"] += 1
            item["last_progress_at"] = now
            item["progress_unknown"] = False
            close_proactive(state, item["id"], now)
    item["data"] = checked
    check_relations(state, item)
    touch(item, now)
