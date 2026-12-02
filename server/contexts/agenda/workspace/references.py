"""验证原生正文中的对象引用及其工作台目标。"""

from __future__ import annotations

from typing import TYPE_CHECKING, Any

from pydantic import TypeAdapter, ValidationError

from server.contexts.agenda.workspace.models import MAX_FILE_REFERENCES, FileReferences
from server.contexts.agenda.workspace.rules import get_item
from server.kernel.errors import ConflictError, InvalidRequestError, NotFoundError

if TYPE_CHECKING:
    from collections.abc import Sequence

    from server.contexts.agenda.workspace.models import FileReference, WorkspaceState

_references = TypeAdapter(FileReferences)
MAX_REFERENCE_HEADER = 6000


def parse_file_references(header: str | None) -> list[FileReference]:
    """从有界 ASCII 请求头解析对象引用，保持原上传协议的二进制正文。"""
    if header is None:
        return []
    if not header.isascii() or len(header) > MAX_REFERENCE_HEADER:
        raise InvalidRequestError("正文引用请求头过长或格式无效")
    try:
        return _references.validate_json(header)
    except ValidationError as exc:
        raise InvalidRequestError("正文引用包含无效的类型、标识或位置") from exc


def validate_file_reference_ranges(
    content: bytes, mime_type: str, references: Sequence[FileReference],
) -> list[dict[str, Any]]:
    """检查引用指向完整且互不重叠的单行 @文字，按正文顺序保存。"""
    if not references:
        return []
    if len(references) > MAX_FILE_REFERENCES:
        raise InvalidRequestError(f"单份文件正文最多可引用 {MAX_FILE_REFERENCES} 个对象")
    if not (mime_type.startswith("text/") or mime_type == "application/markdown"):
        raise InvalidRequestError("只有文本文件支持正文引用")
    try:
        encoded = content.decode("utf-8").encode("utf-16-le")
    except UnicodeError as exc:
        raise InvalidRequestError("正文引用仅支持有效的 UTF-8 文本") from exc

    result: list[dict[str, Any]] = []
    previous_end = 0
    for ref in sorted(references, key=lambda value: value.start):
        if not previous_end <= ref.start < ref.end <= len(encoded) // 2:
            raise InvalidRequestError("正文引用位置越界或重叠")
        try:
            span = encoded[ref.start * 2 : ref.end * 2].decode("utf-16-le")
        except UnicodeDecodeError as exc:
            raise InvalidRequestError("正文引用位置必须在完整字符之间") from exc
        if not span.startswith("@") or not span[1:].strip() or span.splitlines() != [span]:
            raise InvalidRequestError("正文引用必须对应单行 @文字")
        previous_end = ref.end
        result.append(ref.model_dump())
    return result


def check_workspace_reference_targets(
    state: WorkspaceState, incoming: list[dict[str, Any]], previous: list[dict[str, Any]],
) -> tuple[set[str], set[str]]:
    """校验新增工作台引用，返回同样需要确认的人物与公司标识。"""
    # 已授权的引用能随正文位置移动，目标回收后仍保留原标识。
    targets = {(ref["kind"], ref["id"]) for ref in incoming}
    targets.difference_update((ref["kind"], ref["id"]) for ref in previous)
    for kind, identifier in targets:
        if kind in ("file", "matter", "todo"):
            try:
                get_item(state, identifier, kind=kind, active=True)
            except (NotFoundError, ConflictError) as exc:
                raise InvalidRequestError("正文引用必须指向本人已有的活动对象") from exc
    return (
        {identifier for kind, identifier in targets if kind == "person"},
        {identifier for kind, identifier in targets if kind == "organization"},
    )
