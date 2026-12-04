"""「更多」的手动兜底：命令总线的 HTTP 接口（规范第 6、9 节）。

- ``GET /v2/forms?locale=``：全部命令的表单，按 ``spec/forms/v1.schema.json`` 的形状；
- ``POST /v2/commands/{name}``：执行一条命令，返回 ``CommandResult``。请求体通常是 JSON 对象；
  命令的表单里有 ``file`` 字段时也收 ``multipart/form-data``：文件先存进组合根里 ``Storage`` 的
  ``BlobStore``（调用者主人名下，key 在 ``uploads/`` 下），再以 ``BlobRef`` 交给处理函数；大小上限
  见 ``_body``。JSON 请求体里的文件字段只能引用 ``uploads/`` 下的 key，否则 400；
- ``Idempotency-Key`` 请求头原样交给闸门（R0：同一个键上一次结果不明时拒绝），不对已完成的命令
  去重——同一个键再发一次，命令会再执行一次；
- ``GET /v2/queries/{name}``：执行一条查询，查询串就是参数。

命令与查询都经组合根里的 ``CommandBus`` 端口找；权限、闸门、留痕都在它的 ``dispatch`` 里，这里只做
翻译。没登记的命令与查询 404。命令没办成（入参不合法、被闸门拒绝）时，这次上传的文件删掉；第二版
停在门前（``waiting=True``）时不删——门后执行还要用，暂存作废时由门后执行的处理器删（W3-0 契约稿
第 4.1、4.3 节）。响应体里 ``waiting`` 为假、``receipt_ref`` 为空时不出这两个键，第一版的响应体逐字不变。
"""

from __future__ import annotations

import dataclasses
from typing import TYPE_CHECKING, Annotated, Any, cast

import anyio
from fastapi import APIRouter, Depends, Query, Request
from fastapi.encoders import jsonable_encoder

from server.api.v2._body import check_json_file_refs, json_payload, multipart_payload
from server.api.v2.deps import require_scope
from server.kernel.commands import CommandBus, CommandNotFound
from server.kernel.scope import Scope
from server.kernel.storage.ports import Storage

if TYPE_CHECKING:
    from server.composition import Composer
    from server.kernel.commands import CommandResult
    from server.kernel.storage.ports import BlobRef

__all__ = ["router"]

ScopeDep = Annotated[Scope, Depends(require_scope)]


def result_json(result: CommandResult) -> dict[str, Any]:
    """把 ``CommandResult`` 转成响应体；``waiting`` 为假、``receipt_ref`` 为空时不出这两个键。"""
    encoded: dict[str, Any] = jsonable_encoder(dataclasses.asdict(result))
    if not result.waiting:
        del encoded["waiting"]
    if result.receipt_ref is None:
        del encoded["receipt_ref"]
    return encoded


def _field_kinds(bus: CommandBus, name: str) -> dict[str, str]:
    """经命令总线查这条命令的表单字段与控件；没登记抛 ``CommandNotFound``。"""
    for form in bus.forms("zh"):
        if form.command == name:
            return {f.name: f.kind for f in form.fields}
    raise CommandNotFound(f"命令 {name} 没登记")


async def _discard(storage: Storage, scope: Scope, refs: list[BlobRef]) -> None:
    """删掉这次请求存下、但命令没用上的文件。"""
    for ref in refs:
        await storage.blobs.delete(scope, ref)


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
        commands = bus()
        kinds = _field_kinds(commands, name)
        storage = cast("Storage", composer.port(Storage))
        stored: list[BlobRef] = []
        try:
            if request.headers.get("content-type", "").startswith("multipart/form-data"):
                payload = await multipart_payload(request, kinds, scope=scope, storage=storage,
                                                  stored=stored)
            else:
                payload = await json_payload(request)
                check_json_file_refs(payload, kinds)
            # 只把这次请求真正存下的上传交给总线：停在门前时随暂存走，作废时只删它们
            result = await commands.dispatch(
                scope, name, payload, idempotency_key=request.headers.get("Idempotency-Key"),
                upload_keys=tuple(ref.key for ref in stored))
        except BaseException:
            # 被取消时也要删干净：屏蔽取消删完再往上抛
            with anyio.CancelScope(shield=True):
                await _discard(storage, scope, stored)
            raise
        if not result.ok and not result.waiting:
            # 没办成、也不在门前等：这次上传的文件没人引用，删掉
            await _discard(storage, scope, stored)
        return result_json(result)

    @api.get("/queries/{name}")
    async def run_query(name: str, request: Request, scope: ScopeDep) -> dict[str, Any]:
        """执行一条查询；查询串就是参数（同名参数取最后一个）。没登记的 404。"""
        result = await bus().query(scope, name, dict(request.query_params))
        return {"data": jsonable_encoder(result)}

    return api
