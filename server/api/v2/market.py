"""官方市场与插件验签的 HTTP 接口（W4-0 契约稿第 12.1 节，M1 设计稿第 4 节）：``/v2/market/*``。

段 ``v3.market`` 不生效时交回空路由，由 ``/v2`` 的兜底一律 404。
全部路径与 ``docs/architecture/http-api.md`` 预登记完全一致：
- ``GET /v2/market/items``
- ``POST /v2/market/inspect``
- ``POST /v2/market/install``
"""

from __future__ import annotations

import base64
import binascii
import contextlib
import dataclasses
import json
from typing import TYPE_CHECKING, Annotated, Any, cast

from fastapi import APIRouter, Query, Request
from pydantic import BaseModel, ConfigDict
from starlette.datastructures import UploadFile
from starlette.exceptions import HTTPException as StarletteHTTPException

from server.api.v2._body import UPLOADS_PREFIX, PayloadTooLarge, capped, json_payload
from server.api.v2._v3 import v3_active
from server.api.v2.forms import ScopeDep, result_json
from server.kernel.commands import CommandBus
from server.kernel.errors import InvalidRequestError
from server.kernel.ids import new_id
from server.kernel.plugins.market_v3.crypto import signature_from_dict
from server.kernel.plugins.market_v3.errors import SignatureTamperedError
from server.kernel.plugins.market_v3.service import MarketCatalogService
from server.kernel.plugins.ports import MarketCatalogPort
from server.kernel.scope import OWNER_LABEL, Scope
from server.kernel.storage.ports import BlobRef, NotFound, Storage
from spec.plugin import PluginKind  # noqa: TC001 —— FastAPI 运行时解析查询参数注解
from spec.signing import sha256_hex

if TYPE_CHECKING:
    from server.composition import Composer
    from server.kernel.config_sections.v3_market import MarketSection
    from spec.signing import ArchiveSignature

__all__ = ["router"]


class InstallBody(BaseModel):
    """``POST /v2/market/install`` 请求体：官方传 ``plugin_id``，外部传 ``risk_token``。"""

    model_config = ConfigDict(extra="forbid")

    plugin_id: str | None = None
    version: str | None = None
    risk_token: str | None = None
    risk_accepted: bool = False
    archive_base64: str | None = None
    signature: dict[str, Any] | None = None


def _parse_sig(raw: Any) -> ArchiveSignature | None:
    """解析请求体里的可选签名对象或 JSON 字符串。"""
    if raw is None or raw == "":
        return None
    if isinstance(raw, str):
        try:
            raw = json.loads(raw)
        except ValueError as exc:
            raise SignatureTamperedError(f"签名 JSON 不合法：{exc}") from exc
    if not isinstance(raw, dict):
        raise SignatureTamperedError("签名必须是 JSON 对象")
    return signature_from_dict(raw)


def _decode_b64(encoded: str, *, max_bytes: int) -> bytes:
    """解码 base64 归档字节并校验体积上限。"""
    try:
        data = base64.b64decode(encoded, validate=True)
    except (binascii.Error, ValueError) as exc:
        raise InvalidRequestError(f"archive_base64 不是合法 base64：{exc}") from exc
    if len(data) > max_bytes:
        raise PayloadTooLarge(f"归档体积超过上限 {max_bytes} 字节")
    return data


async def _read_inspect_input(
    request: Request,
    *,
    scope: Scope,
    storage: Storage,
    max_bytes: int,
) -> tuple[bytes, ArchiveSignature | None]:
    """从 multipart 上传或 JSON 请求体中读出归档字节与可选签名。"""
    content_type = request.headers.get("content-type", "")
    if content_type.startswith("multipart/form-data"):
        limited = capped(request, max_bytes + 1024 * 1024)
        try:
            async with limited.form(max_files=2) as form:
                upload = form.get("archive") or form.get("file")
                if not isinstance(upload, UploadFile):
                    raise InvalidRequestError("multipart 请求必须包含 archive 或 file 文件字段")
                raw = await upload.read(max_bytes + 1)
                if len(raw) > max_bytes:
                    raise PayloadTooLarge(f"插件归档超过上限 {max_bytes} 字节")
                sig = _parse_sig(form.get("signature"))
                return raw, sig
        except StarletteHTTPException as exc:
            raise InvalidRequestError(f"multipart 请求体不合法：{exc.detail}") from exc
    body = await json_payload(request)
    allowed = {"archive_base64", "blob_key", "signature"}
    extra = set(body) - allowed
    if extra:
        raise InvalidRequestError(f"不允许的多余字段：{', '.join(sorted(extra))}")
    sig = _parse_sig(body.get("signature"))
    if isinstance(body.get("archive_base64"), str):
        return _decode_b64(body["archive_base64"], max_bytes=max_bytes), sig
    blob_key = body.get("blob_key")
    if isinstance(blob_key, str):
        if not blob_key.startswith(UPLOADS_PREFIX) or ".." in blob_key.split("/"):
            raise InvalidRequestError(f"blob_key 必须指向 {UPLOADS_PREFIX} 下的已上传文件")
        try:
            raw = await storage.blobs.get(scope, BlobRef(blob_key, 0, "application/zip"))
        except NotFound as exc:
            raise InvalidRequestError("指定的上传归档不存在") from exc
        if len(raw) > max_bytes:
            raise PayloadTooLarge(f"插件归档超过上限 {max_bytes} 字节")
        return raw, sig
    raise InvalidRequestError("请上传 archive 文件，或提供 archive_base64 / blob_key")


def router(composer: Composer) -> APIRouter:
    """官方市场三条 HTTP 接口；段关着时交回空路由。"""
    api = APIRouter()
    if not v3_active(composer, "market") or "market.items" not in composer.queries():
        return api

    section = cast("MarketSection", composer.v3_section("market"))

    def bus() -> CommandBus:
        """组合根里的命令总线。"""
        return cast("CommandBus", composer.port(CommandBus))

    def storage() -> Storage:
        """组合根里的存储端口。"""
        return cast("Storage", composer.port(Storage))

    def market() -> MarketCatalogPort:
        """组合根里的市场端口。"""
        return cast("MarketCatalogPort", composer.port(MarketCatalogPort))

    @api.get("/market/items")
    async def items(
        scope: ScopeDep,
        kind: Annotated[PluginKind | None, Query()] = None,
        q: Annotated[str, Query()] = "",
        locale: Annotated[str, Query()] = "zh-CN",
    ) -> dict[str, Any]:
        """按种类与关键词检索官方市场插件目录。"""
        result = await bus().query(
            scope, "market.items", {"kind": kind, "q": q, "locale": locale}
        )
        return {"items": result["items"]}

    @api.post("/market/inspect")
    async def inspect(request: Request, scope: ScopeDep) -> dict[str, Any]:
        """对插件归档执行静态安全硬门禁、验签与风险预检；非官方包签发 15 分钟 ``risk_token``。"""
        raw, sig = await _read_inspect_input(
            request, scope=scope, storage=storage(), max_bytes=section.max_archive_bytes
        )
        port = market()
        if isinstance(port, MarketCatalogService):
            inspected = await port.inspect_for_owner(scope, raw, signature=sig)
            return {
                "manifest": inspected.manifest.model_dump(mode="json", by_alias=True),
                "report": {
                    **dataclasses.asdict(inspected.report),
                    "warnings": list(inspected.report.warnings),
                    "permissions": inspected.report.permissions.model_dump(
                        mode="json", by_alias=True
                    ),
                },
                "archive_sha256": inspected.archive_sha256,
                "risk_token": inspected.risk_token,
                "card": inspected.card,
            }
        manifest, report = await port.inspect_archive(raw)
        return {
            "manifest": manifest.model_dump(mode="json", by_alias=True),
            "report": {
                **dataclasses.asdict(report),
                "warnings": list(report.warnings),
                "permissions": report.permissions.model_dump(mode="json", by_alias=True),
            },
            "archive_sha256": sha256_hex(raw),
            "risk_token": None,
            "card": None,
        }

    @api.post("/market/install")
    async def install(body: InstallBody, request: Request, scope: ScopeDep) -> dict[str, Any]:
        """安装官方市场插件，或凭本人 ``risk_token`` 与 ``risk_accepted=true`` 安装外部插件。"""
        idem = request.headers.get("Idempotency-Key")
        if body.plugin_id is not None and body.risk_token is None and body.archive_base64 is None:
            result = await bus().dispatch(
                scope,
                "market.install_official",
                {"plugin_id": body.plugin_id, "version": body.version},
                idempotency_key=idem,
            )
            return result_json(result)
        if body.plugin_id is not None:
            raise InvalidRequestError("官方安装（plugin_id）与外部安装参数不能混传")
        uploaded: BlobRef | None = None
        payload: dict[str, Any] = {
            "risk_token": body.risk_token,
            "risk_accepted": body.risk_accepted,
        }
        if body.signature is not None:
            payload["signature_json"] = json.dumps(body.signature, ensure_ascii=False)
        if body.archive_base64 is not None:
            raw = _decode_b64(body.archive_base64, max_bytes=section.max_archive_bytes)
            uploaded = await storage().blobs.put(
                scope,
                f"{UPLOADS_PREFIX}{new_id('mkt')}",
                raw,
                content_type="application/zip",
                label=OWNER_LABEL,
            )
            payload["archive_file"] = dataclasses.asdict(uploaded)
        try:
            result = await bus().dispatch(
                scope,
                "market.install_external",
                payload,
                idempotency_key=idem,
                upload_keys=(uploaded.key,) if uploaded is not None else (),
            )
        finally:
            if uploaded is not None:
                with contextlib.suppress(NotFound):
                    await storage().blobs.delete(scope, uploaded)
        return result_json(result)

    return api
