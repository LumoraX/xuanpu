"""「更多」的手动兜底：命令总线的 HTTP 接口（规范第 6、9 节）。

- ``GET /v2/forms?locale=``：全部命令的表单，按 ``spec/forms/v1.schema.json`` 的形状；
- ``POST /v2/commands/{name}``：执行一条命令，返回 ``CommandResult``。请求体通常是 JSON 对象；
  命令的表单里有 ``file`` 字段时也收 ``multipart/form-data``：文件先存进组合根里 ``Storage`` 的
  ``BlobStore``（调用者主人名下），再以 ``BlobRef`` 交给处理函数；
- ``GET /v2/queries/{name}``：执行一条查询，查询串就是参数。

权限、闸门、留痕都在命令总线的 ``dispatch`` 里，这里只做翻译。没登记的命令与查询 404。
"""

from __future__ import annotations

import dataclasses
import json
from typing import TYPE_CHECKING, Annotated, Any, cast

import anyio
from fastapi import APIRouter, Depends, Query, Request
from fastapi.encoders import jsonable_encoder
from starlette.datastructures import UploadFile

from server.api.v2.deps import require_scope
from server.kernel.commands import CommandBus, CommandNotFound
from server.kernel.errors import InvalidRequestError
from server.kernel.ids import new_id
from server.kernel.scope import OWNER_LABEL, Scope
from server.kernel.storage.ports import Storage

if TYPE_CHECKING:
    from server.composition import Composer
    from server.kernel.commands import CommandResult, CommandSpec
    from server.kernel.storage.ports import BlobRef

__all__ = ["MAX_UPLOAD_BYTES", "router"]

MAX_UPLOAD_BYTES = 25 * 1024 * 1024
"""单个上传文件的上限，与对话里附件的上限一致。"""

MAX_UPLOAD_FILES = 8
"""一次命令最多带几个文件。"""

ScopeDep = Annotated[Scope, Depends(require_scope)]


def result_json(result: CommandResult) -> dict[str, Any]:
    """把 ``CommandResult`` 转成响应体。"""
    encoded: dict[str, Any] = jsonable_encoder(dataclasses.asdict(result))
    return encoded


async def _json_payload(request: Request) -> dict[str, Any]:
    """JSON 请求体；没有请求体就是空对象，不是对象报 400。"""
    body = await request.body()
    if not body:
        return {}
    try:
        data = json.loads(body)
    except ValueError as exc:
        raise InvalidRequestError("请求体不是合法的 JSON") from exc
    if not isinstance(data, dict):
        raise InvalidRequestError("请求体须是 JSON 对象")
    return data


async def _store_upload(storage: Storage, scope: Scope, upload: UploadFile) -> BlobRef:
    """把一个上传的文件存进主人名下的 ``BlobStore``；超过上限报 400。"""
    data = await upload.read(MAX_UPLOAD_BYTES + 1)
    if len(data) > MAX_UPLOAD_BYTES:
        raise InvalidRequestError(f"文件 {upload.filename} 超过 {MAX_UPLOAD_BYTES} 字节")
    # 没写类型的文件部分按 RFC 7578 是未知二进制
    content_type = upload.content_type or "application/octet-stream"
    return await storage.blobs.put(scope, f"uploads/{new_id('upl')}", data,
                                   content_type=content_type, label=OWNER_LABEL)


async def _multipart_payload(request: Request, spec: CommandSpec, scope: Scope,
                             storage: Storage, stored: list[BlobRef]) -> dict[str, Any]:
    """``multipart/form-data`` 请求体：文件字段存成 ``BlobRef``，其余字段原样是字符串。

    存下的文件追加进 ``stored``，命令没办成时由调用方删掉。
    """
    kinds = {f.name: f.kind for f in spec.form.fields}
    payload: dict[str, Any] = {}
    # 上传的临时文件在离开上下文时关掉
    async with request.form(max_files=MAX_UPLOAD_FILES) as form:
        for name in form:
            await _form_field(name, form.getlist(name), kinds.get(name), payload,
                              storage=storage, scope=scope, stored=stored)
    return payload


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


def router(composer: Composer) -> APIRouter:
    """命令总线的三条接口。"""
    api = APIRouter()

    def bus() -> CommandBus:
        """组合根里的命令总线（开关开着时 ``compose_all`` 保证有）。"""
        return cast("CommandBus", composer.port(CommandBus))

    @api.get("/forms")
    async def list_forms(scope: ScopeDep, locale: Annotated[str, Query()] = "zh") -> dict[str, Any]:
        """全部命令的表单；不支持的语言 400。"""
        del scope  # 要登录，但表单与主人无关
        return {"forms": [form.as_json() for form in bus().forms(locale)]}

    @api.post("/commands/{name}")
    async def run_command(name: str, request: Request, scope: ScopeDep) -> dict[str, Any]:
        """执行一条命令；含文件字段的命令也收 ``multipart/form-data``。"""
        spec = composer.commands().get(name)
        if spec is None:
            raise CommandNotFound(f"命令 {name} 没登记")
        stored: list[BlobRef] = []
        storage = cast("Storage", composer.port(Storage))
        try:
            if request.headers.get("content-type", "").startswith("multipart/form-data"):
                payload = await _multipart_payload(request, spec, scope, storage, stored)
            else:
                payload = await _json_payload(request)
            result = await bus().dispatch(scope, name, payload,
                                          idempotency_key=request.headers.get("Idempotency-Key"))
        except BaseException:
            # 被取消时也要删干净：屏蔽取消删完再往上抛
            with anyio.CancelScope(shield=True):
                await _discard(storage, scope, stored)
            raise
        if not result.ok:
            # 没办成（入参不合法、被闸门拦下）：这次上传的文件没人引用，删掉
            await _discard(storage, scope, stored)
        return result_json(result)

    @api.get("/queries/{name}")
    async def run_query(name: str, request: Request, scope: ScopeDep) -> dict[str, Any]:
        """执行一条查询；查询串就是参数（同名参数取最后一个）。"""
        if name not in composer.queries():
            raise CommandNotFound(f"查询 {name} 没登记")
        result = await bus().query(scope, name, dict(request.query_params))
        return {"data": jsonable_encoder(result)}

    return api


async def _discard(storage: Storage, scope: Scope, refs: list[BlobRef]) -> None:
    """删掉这次请求存下、但命令没用上的文件。"""
    for ref in refs:
        await storage.blobs.delete(scope, ref)
