"""原始资料发件箱以稳定标识记录来源，不复制正本或对话正文。"""

from __future__ import annotations

from dataclasses import dataclass
from typing import TYPE_CHECKING, Any, Literal

if TYPE_CHECKING:
    from collections.abc import Iterator

    from server.contexts.agenda.workspace.models import WorkspaceState

MaterialKind = Literal["file", "attachment", "external", "message"]
MaterialCursor = tuple[float, str]


@dataclass(frozen=True, slots=True)
class MaterialEvent:
    """绑定本人正本位置和记录时间的不可变事件。"""

    id: str
    kind: MaterialKind
    created_at: float
    file_id: str | None = None
    revision: int | None = None
    message_id: int | None = None

    @property
    def cursor(self) -> MaterialCursor:
        """同一时刻仍有确定顺序，跨页不漏条目。"""
        return self.created_at, self.id


@dataclass(frozen=True, slots=True)
class MaterialWindow:
    """时区换算后的半开时间区间及倒序分页锚点。"""

    start: float
    end: float
    before: MaterialCursor
    limit: int


@dataclass(frozen=True, slots=True)
class MaterialRow:
    """事件命中后复核得到的本人正本元数据。"""

    event: MaterialEvent
    record: dict[str, Any]


def personal_message(row: dict[str, Any]) -> bool:
    """原始输入保留主人原话，排除管家回复及受到来源保护的共享消息。"""
    return row["role"] == "user" and not (
        row.get("source_context_id") or row.get("sources") or row.get("source_blocked")
    )


def input_file(item: dict[str, Any]) -> bool:
    """管家自动生成的产物留在管家空间，避免反复作为新输入。"""
    return item["kind"] == "file" and not item["data"].get("butler_delivery_id")


def file_material_kind(item: dict[str, Any], version: dict[str, Any]) -> MaterialKind:
    """显式上传来源优先，旧版本通过媒体类型识别附件。"""
    mime = version["mime_type"]
    if item["data"].get("input_kind") == "attachment" or not (
        mime.startswith("text/") or mime == "application/markdown"
    ):
        return "attachment"
    return "file"


def new_material_events(
    previous: WorkspaceState, state: WorkspaceState,
) -> Iterator[MaterialEvent]:
    """从同一写事务的新正本推导事件，覆盖普通编辑、历史恢复和导入。"""
    for identifier, item in state.items.items():
        if not input_file(item):
            continue
        if identifier not in previous.items and item["data"].get("source_url"):
            yield MaterialEvent(
                f"file:{identifier}:0", "external", item["created_at"], file_id=identifier,
            )
        old_count = len(previous.versions.get(identifier, []))
        for version in state.versions.get(identifier, [])[old_count:]:
            revision = version["revision"]
            yield MaterialEvent(
                f"file:{identifier}:{revision}", file_material_kind(item, version),
                version["created_at"], file_id=identifier, revision=revision,
            )
    # PostgreSQL 只在状态中留新消息，内存快照则还含有旧消息。
    for message in state.messages[len(previous.messages):]:
        if personal_message(message):
            yield MaterialEvent(
                f"message:{message['id']}", "message", message["created_at"],
                message_id=message["id"],
            )
