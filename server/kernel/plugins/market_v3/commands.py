"""官方市场领域命令、查询与声明式表单（W4-0 契约稿第 12.2 节，M1 设计稿第 4 节）。

- 命令（归「更多 · 连接」``connections`` 栏，``effect=OWNER_DOMAIN``，``touches={"plugin"}``，
  只在主人/组织管理员作用域放行）：
  - ``market.install_official``（可撤回，反向为 ``plugins.uninstall``）；
  - ``market.install_external``（需本人持有效 ``risk_token`` 与 ``risk_accepted=True``）。
- 查询：
  - ``market.items``（按种类与关键词搜索已验签市场索引）；
  - ``market.inspect``（只读预检上传的归档）。
"""

from __future__ import annotations

import base64
import binascii
import dataclasses
import json
from typing import TYPE_CHECKING, Any

from pydantic import BaseModel, ConfigDict, Field

from server.kernel.commands import CommandContext, CommandResult, CommandSpec, QuerySpec
from server.kernel.errors import InvalidRequestError
from server.kernel.forms import FormSpec, form_from_model
from server.kernel.gate.ports import EffectClass, UndoRegistry
from server.kernel.plugins.market_v3.crypto import signature_from_dict
from server.kernel.plugins.market_v3.errors import SignatureTamperedError
from server.kernel.storage.ports import BlobRef, NotFound, Storage
from spec.plugin import PluginKind  # noqa: TC001 —— pydantic 运行时解析字段注解

if TYPE_CHECKING:
    from collections.abc import Callable

    from server.kernel.plugins.market_v3.service import MarketCatalogService
    from server.kernel.plugins.ports import InstalledPlugin, MarketListing
    from server.kernel.scope import Scope
    from spec.signing import ArchiveSignature


class InstallOfficialInput(BaseModel):
    """安装官方市场插件的命令入参。"""

    model_config = ConfigDict(extra="forbid")

    plugin_id: str = Field(
        min_length=1,
        max_length=128,
        json_schema_extra={"label": {"zh": "插件标识", "en": "Plugin ID"}},
    )
    version: str | None = Field(
        default=None,
        max_length=64,
        json_schema_extra={"label": {"zh": "版本号（留空装最新）", "en": "Version (optional)"}},
    )


class InstallExternalInput(BaseModel):
    """安装市场之外插件的命令入参（配合 ``risk_token`` 与显式 ``risk_accepted``）。"""

    model_config = ConfigDict(extra="forbid")

    archive_file: BlobRef | None = Field(
        default=None,
        json_schema_extra={"label": {"zh": "插件归档（.zip）", "en": "Plugin archive (.zip)"}},
    )
    risk_token: str | None = Field(
        default=None,
        max_length=128,
        json_schema_extra={"label": {"zh": "风险确认令牌", "en": "Risk acceptance token"}},
    )
    risk_accepted: bool = Field(
        default=False,
        json_schema_extra={
            "label": {"zh": "我已知晓并接受未审核风险", "en": "I accept third-party plugin risks"}
        },
    )
    signature_json: str | None = Field(
        default=None,
        json_schema_extra={
            "label": {"zh": "归档签名 JSON（可选）", "en": "Archive signature JSON (optional)"},
            "multiline": True,
        },
    )


class MarketItemsQuery(BaseModel):
    """查询官方市场插件列表的入参。"""

    model_config = ConfigDict(extra="forbid")

    kind: PluginKind | None = None
    q: str = ""
    locale: str = "zh-CN"


class MarketInspectQuery(BaseModel):
    """只读预检插件归档的查询入参（支持 ``blob_key`` 或 ``archive_base64``）。"""

    model_config = ConfigDict(extra="forbid")

    blob_key: str | None = None
    archive_base64: str | None = None


def _listing_to_dict(item: MarketListing) -> dict[str, Any]:
    """把 ``MarketListing`` 转成对外 JSON 字典。"""
    return {
        "plugin_id": item.plugin_id,
        "version": item.version,
        "kind": item.kind,
        "isolation": item.isolation,
        "display_name": dict(item.display_name),
        "summary": dict(item.summary),
        "permissions": item.permissions.model_dump(mode="json", by_alias=True),
        "eval_score": item.eval_score,
        "signed_by_official": item.signed_by_official,
        "download_url": item.download_url,
        "archive_sha256": item.archive_sha256,
    }


def _installed_to_dict(item: InstalledPlugin) -> dict[str, Any]:
    """把 ``InstalledPlugin`` 转成对外 JSON 字典。"""
    return {
        "plugin_id": item.plugin_id,
        "version": item.version,
        "kind": item.kind,
        "isolation": item.isolation,
        "enabled": item.enabled,
        "source": item.source,
        "granted_permissions": item.granted_permissions.model_dump(mode="json", by_alias=True),
        "installed_at": item.installed_at.isoformat(),
        "previous_version": item.previous_version,
    }


def _parse_optional_signature(raw: str | None) -> ArchiveSignature | None:
    """解析可选的签名 JSON 字符串；格式不对直接抛 ``SignatureTamperedError``。"""
    if raw is None or not raw.strip():
        return None
    try:
        parsed = json.loads(raw)
    except ValueError as exc:
        raise SignatureTamperedError(f"签名 JSON 解析失败：{exc}") from exc
    if not isinstance(parsed, dict):
        raise SignatureTamperedError("签名 JSON 必须是对象")
    return signature_from_dict(parsed)


class MarketCommands:
    """官方市场命令与查询处理器。"""

    def __init__(
        self,
        *,
        service: Callable[[], MarketCatalogService],
        storage: Callable[[], Storage],
        undo: Callable[[], UndoRegistry],
    ) -> None:
        """注入市场服务、存储与撤回登记处。"""
        self._service = service
        self._storage = storage
        self._undo = undo

    async def install_official(
        self,
        scope: Scope,
        model: BaseModel,
        ctx: CommandContext,
    ) -> CommandResult:
        """执行 ``market.install_official``：按拓扑序验签安装并登记撤回句柄。"""
        del ctx
        assert isinstance(model, InstallOfficialInput)
        installed = await self._service().install_official(
            scope, model.plugin_id, version=model.version
        )
        primary = installed[-1]
        handle = await self._undo().register(
            scope,
            command="plugins.uninstall",
            inverse={"plugin_id": primary.plugin_id, "data_action": "keep"},
            summary=f"卸载官方插件 {primary.plugin_id}",
        )
        return CommandResult(
            ok=True,
            data={
                "plugin": _installed_to_dict(primary),
                "installed": [_installed_to_dict(item) for item in installed],
            },
            undo=handle,
        )

    async def install_external(
        self,
        scope: Scope,
        model: BaseModel,
        ctx: CommandContext,
    ) -> CommandResult:
        """执行 ``market.install_external``：核验风险令牌或归档签名并完成安装。"""
        del ctx
        assert isinstance(model, InstallExternalInput)
        archive_bytes: bytes | None = None
        if model.archive_file is not None:
            try:
                archive_bytes = await self._storage().blobs.get(scope, model.archive_file)
            except NotFound as exc:
                raise InvalidRequestError("上传的插件归档文件不存在或已过期") from exc
        signature = _parse_optional_signature(model.signature_json)
        installed = await self._service().install_external(
            scope,
            risk_token=model.risk_token,
            archive=archive_bytes,
            signature=signature,
            risk_accepted=model.risk_accepted,
        )
        handle = await self._undo().register(
            scope,
            command="plugins.uninstall",
            inverse={"plugin_id": installed.plugin_id, "data_action": "keep"},
            summary=f"卸载外部插件 {installed.plugin_id}",
        )
        return CommandResult(
            ok=True,
            data={"plugin": _installed_to_dict(installed)},
            undo=handle,
        )

    async def query_items(self, scope: Scope, model: BaseModel) -> dict[str, Any]:
        """执行只读查询 ``market.items``。"""
        assert isinstance(model, MarketItemsQuery)
        listings = await self._service().search(
            scope, kind=model.kind, query=model.q, locale=model.locale
        )
        return {"items": [_listing_to_dict(item) for item in listings]}

    async def query_inspect(self, scope: Scope, model: BaseModel) -> dict[str, Any]:
        """执行只读查询 ``market.inspect``（不签发写令牌，仅返回清单与风险报告）。"""
        assert isinstance(model, MarketInspectQuery)
        if model.blob_key:
            if not model.blob_key.startswith("uploads/") or ".." in model.blob_key.split("/"):
                raise InvalidRequestError("blob_key 必须指向 uploads/ 下的已上传归档")
            try:
                raw = await self._storage().blobs.get(
                    scope, BlobRef(model.blob_key, 0, "application/zip")
                )
            except NotFound as exc:
                raise InvalidRequestError("指定的上传归档不存在") from exc
        elif model.archive_base64:
            try:
                raw = base64.b64decode(model.archive_base64, validate=True)
            except (binascii.Error, ValueError) as exc:
                raise InvalidRequestError(f"archive_base64 不是合法 base64：{exc}") from exc
        else:
            raise InvalidRequestError("请提供 blob_key 或 archive_base64")
        manifest, report = await self._service().inspect_archive(raw)
        return {
            "manifest": manifest.model_dump(mode="json", by_alias=True),
            "report": {
                **dataclasses.asdict(report),
                "warnings": list(report.warnings),
                "permissions": report.permissions.model_dump(mode="json", by_alias=True),
            },
        }


def _form_with_list(model: type[BaseModel]) -> FormSpec:
    """为市场安装命令导出归属 ``connections`` 栏且绑定 ``market.items`` 列表的表单。"""
    base = form_from_model(model, section="connections")
    return FormSpec(fields=base.fields, section=base.section, list_query="market.items")


def command_specs(commands: MarketCommands) -> tuple[CommandSpec, ...]:
    """返回 M1 要向命令总线登记的两条领域命令。"""
    return (
        CommandSpec(
            name="market.install_official",
            input_model=InstallOfficialInput,
            handler=commands.install_official,
            form=_form_with_list(InstallOfficialInput),
            effect=EffectClass.OWNER_DOMAIN,
            title={"zh": "从官方市场安装插件", "en": "Install official market plugin"},
            change="create",
            touches=frozenset({"plugin"}),
            undoable=True,
        ),
        CommandSpec(
            name="market.install_external",
            input_model=InstallExternalInput,
            handler=commands.install_external,
            form=_form_with_list(InstallExternalInput),
            effect=EffectClass.OWNER_DOMAIN,
            title={"zh": "安装外部插件（需风险确认）", "en": "Install external plugin"},
            change="create",
            touches=frozenset({"plugin"}),
            undoable=True,
        ),
    )


def query_specs(commands: MarketCommands) -> tuple[QuerySpec, ...]:
    """返回 M1 要向命令总线登记的两条只读查询。"""
    return (
        QuerySpec(
            name="market.items",
            params_model=MarketItemsQuery,
            handler=commands.query_items,
        ),
        QuerySpec(
            name="market.inspect",
            params_model=MarketInspectQuery,
            handler=commands.query_inspect,
        ),
    )


__all__ = [
    "InstallExternalInput",
    "InstallOfficialInput",
    "MarketCommands",
    "MarketInspectQuery",
    "MarketItemsQuery",
    "command_specs",
    "query_specs",
]
