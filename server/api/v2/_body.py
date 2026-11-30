"""``/v2`` 命令接口的请求体：大小上限、JSON 与 multipart 的解析。

上限分两道：``Content-Length`` 超了当场 413，不读请求体；没写或写小了也没用——读请求体时按实际
收到的字节数计数，超了立即 413，不会把不限量的数据先落到临时文件里。
"""

from __future__ import annotations

import json
from typing import TYPE_CHECKING, Any

from starlette.datastructures import UploadFile
from starlette.exceptions import HTTPException as StarletteHTTPException
from starlette.requests import Request

from server.kernel.errors import InvalidRequestError
from server.kernel.ids import new_id
from server.kernel.scope import OWNER_LABEL

if TYPE_CHECKING:
    from starlette.types import Message

    from server.kernel.scope import Scope
    from server.kernel.storage.ports import BlobRef, Storage

__all__ = [
    "MAX_JSON_BYTES",
    "MAX_MULTIPART_BYTES",
    "MAX_UPLOAD_BYTES",
    "MAX_UPLOAD_FILES",
    "PayloadTooLarge",
    "capped",
    "json_payload",
    "multipart_payload",
]

MiB = 1024 * 1024
MAX_UPLOAD_BYTES = 25 * MiB
"""单个上传文件的上限，与对话里附件的上限一致。"""
MAX_UPLOAD_FILES = 8
"""一次命令最多带几个文件。"""
MAX_MULTIPART_BYTES = MAX_UPLOAD_FILES * MAX_UPLOAD_BYTES + MiB
"""multipart 请求体的总上限：8 个 25 MiB 的文件再加 1 MiB 给文本字段与分隔，共 201 MiB。"""
MAX_JSON_BYTES = MiB
"""JSON 请求体的上限。"""


class PayloadTooLarge(InvalidRequestError):
    """请求体超过上限。"""

    code = "payload_too_large"
    status = 413


def capped(request: Request, limit: int) -> Request:
    """包一层只许读 ``limit`` 字节的请求；``Content-Length`` 已经超了就当场抛 ``PayloadTooLarge``。"""
    declared = request.headers.get("content-length")
    if declared is not None:
        try:
            size = int(declared)
        except ValueError as exc:
            raise InvalidRequestError("Content-Length 不是整数") from exc
        if size > limit:
            raise PayloadTooLarge(f"请求体超过上限 {limit} 字节")
    receive = request.receive
    received = 0

    async def limited() -> Message:
        """照常收，按实际字节数计数，超了就抛。"""
        nonlocal received
        message = await receive()
        if message["type"] == "http.request":
            received += len(message.get("body", b""))
            if received > limit:
                raise PayloadTooLarge(f"请求体超过上限 {limit} 字节")
        return message

    return Request(request.scope, limited)


async def json_payload(request: Request) -> dict[str, Any]:
    """JSON 请求体（至多 ``MAX_JSON_BYTES``）；没有请求体就是空对象，不是对象报 400。"""
    body = await capped(request, MAX_JSON_BYTES).body()
    if not body:
        return {}
    try:
        data = json.loads(body)
    except ValueError as exc:
        raise InvalidRequestError("请求体不是合法的 JSON") from exc
    if not isinstance(data, dict):
        raise InvalidRequestError("请求体须是 JSON 对象")
    return data


UPLOADS_PREFIX = "uploads/"
"""经 ``/v2`` 上传的文件在主人 ``BlobStore`` 里的 key 前缀。"""


def check_json_file_refs(payload: dict[str, Any], kinds: dict[str, str]) -> None:
    """JSON 请求体里的文件字段只能引用调用者自己上传过的文件：key 要在 ``uploads/`` 下。

    ``BlobStore`` 按主人隔离，所以 key 只会在调用者名下解析；这里再挡住指向主人名下其他对象
    （别的线存的文件、导出包）的引用，以及带 ``..`` 段或空段的 key。值不是对象的交给入参校验去拒。
    不合规则报 400（``InvalidRequestError``）。
    """
    for name, kind in kinds.items():
        value = payload.get(name)
        if kind != "file" or not isinstance(value, dict):
            continue
        key = value.get("key")
        if not (isinstance(key, str) and key.startswith(UPLOADS_PREFIX)
                and all(part not in ("", ".", "..") for part in key.split("/"))):
            raise InvalidRequestError(f"字段 {name} 的文件引用只能指向你上传的文件（{UPLOADS_PREFIX}…）")


async def multipart_payload(request: Request, kinds: dict[str, str], *, scope: Scope,
                            storage: Storage, stored: list[BlobRef]) -> dict[str, Any]:
    """``multipart/form-data`` 请求体：文件字段存成 ``BlobRef``，其余字段原样是字符串。

    ``kinds`` 是表单字段名到控件的映射。存下的文件追加进 ``stored``，命令没办成时由调用方删掉。
    请求体坏了、文件太多都报 400（标准错误信封），超过总上限 413。
    """
    payload: dict[str, Any] = {}
    limited = capped(request, MAX_MULTIPART_BYTES)
    try:
        # 上传的临时文件在离开上下文时关掉
        async with limited.form(max_files=MAX_UPLOAD_FILES) as form:
            for name in form:
                await _form_field(name, form.getlist(name), kinds.get(name), payload,
                                  storage=storage, scope=scope, stored=stored)
    except StarletteHTTPException as exc:
        raise InvalidRequestError(f"multipart 请求体不合法：{exc.detail}") from exc
    return payload


async def _store_upload(storage: Storage, scope: Scope, upload: UploadFile) -> BlobRef:
    """把一个上传的文件存进主人名下的 ``BlobStore``；超过单个文件的上限报 413。"""
    data = await upload.read(MAX_UPLOAD_BYTES + 1)
    if len(data) > MAX_UPLOAD_BYTES:
        raise PayloadTooLarge(f"文件 {upload.filename} 超过 {MAX_UPLOAD_BYTES} 字节")
    # 没写类型的文件部分按 RFC 7578 是未知二进制
    content_type = upload.content_type or "application/octet-stream"
    return await storage.blobs.put(scope, f"{UPLOADS_PREFIX}{new_id('upl')}", data,
                                   content_type=content_type, label=OWNER_LABEL)


async def _form_field(name: str, values: list[UploadFile | str], kind: str | None,
                      payload: dict[str, Any], *, storage: Storage, scope: Scope,
                      stored: list[BlobRef]) -> None:
    """把表单里的一个字段放进入参：文件字段存成 ``BlobRef``，多选是列表，其余是一个字符串。"""
    uploads = [v for v in values if isinstance(v, UploadFile)]
    texts = [v for v in values if isinstance(v, str)]
    if kind == "file":
        if len(values) != 1 or len(uploads) != 1:
            raise InvalidRequestError(f"字段 {name} 要正好一个文件")
        ref = await _store_upload(storage, scope, uploads[0])
        stored.append(ref)
        payload[name] = ref
    elif uploads:
        raise InvalidRequestError(f"字段 {name} 不收文件")
    elif kind == "multiselect":
        payload[name] = texts
    elif len(texts) != 1:
        raise InvalidRequestError(f"字段 {name} 只能给一个值")
    else:
        payload[name] = texts[0]
