"""连接的命令与查询：六条命令（连、回调、断开、开关能力、定正本、搜索设置）与一条总览查询。

命令的表单由入参模型导出（红线 8：不靠模型也能在「更多」里连、断、改）。授权码与 state 可以在
「更多」里手动粘贴兜底。API 密钥是 ``SecretStr``：只进保管库，不进结果、事件、文档或日志。
改设置的命令都带撤回；断开与发起、回调没有可撤的东西，写 ``undoable=False``。
"""

from __future__ import annotations

from dataclasses import replace
from typing import TYPE_CHECKING, Literal

from pydantic import BaseModel, Field, SecretStr

from server.contexts.connections.application.oauth import AttemptInvalid
from server.contexts.connections.application.settings import SearchSettingsInvalid
from server.contexts.connections.domain.models import NeedsAuthorization
from server.kernel.commands import CommandResult, CommandSpec, QuerySpec
from server.kernel.forms import form_from_model
from server.kernel.gate.ports import EffectClass

if TYPE_CHECKING:
    from pydantic.types import JsonDict

    from server.contexts.connections.application import Provider
    from server.contexts.connections.application.oauth import OAuthFlow
    from server.contexts.connections.application.settings import ConnectionSettings
    from server.kernel.commands import CommandContext
    from server.kernel.forms import FormSpec
    from server.kernel.gate.ports import UndoRegistry
    from server.kernel.scope import Scope

__all__ = ["command_specs", "query_specs"]

SECTION = "connections"
NOTICES = {"feishu": "请到飞书里移除玄圃的授权",
           "google": "请到 Google 账号的安全设置里移除玄圃的访问权限"}
"""对方那边没撤掉授权时，提示主人自己去移除。"""
NEEDS_AUTH_REASON = "这一类还没授权：请先在连接里加上它"

Kind = Literal["calendar", "todo", "contact", "mail", "doc", "message", "self_message"]
SendableKind = Literal["calendar", "todo", "contact", "mail", "doc", "message", "self_message",
                       "mail_send", "message_send", "calendar_invite"]
"""第二版对外段开着时能开关、能授权的种类：第一版的加三种发送能力（N1 稿第 5.6 节）。"""


def _label(zh: str, en: str) -> JsonDict:
    """字段文案：中英都给。"""
    return {"label": {"zh": zh, "en": en}}


class ConnectInput(BaseModel):
    """发起连接的入参。"""

    provider: Literal["google", "feishu"] = Field(
        json_schema_extra=_label("连哪一家", "Provider"))
    capabilities: list[Kind] | None = Field(
        None, json_schema_extra=_label("要加的能力（不选则用默认）", "Capabilities to add"))
    browser_hash: str | None = Field(
        None, json_schema_extra=_label("浏览器绑定", "Browser binding"))


class SendConnectInput(ConnectInput):
    """第二版对外段开着时发起连接的入参：能力里多了三种发送能力。"""

    capabilities: list[SendableKind] | None = Field(  # type: ignore[assignment]
        None, json_schema_extra=_label("要加的能力（不选则用默认）", "Capabilities to add"))


class CompleteInput(BaseModel):
    """授权回调的入参（也可在「更多」里手动粘贴）。"""

    provider: Literal["google", "feishu"] = Field(
        json_schema_extra=_label("哪一家", "Provider"))
    code: str = Field(json_schema_extra=_label("授权码", "Authorization code"))
    state: str = Field(json_schema_extra=_label("state", "State"))
    browser_hash: str | None = Field(
        None, json_schema_extra=_label("浏览器绑定", "Browser binding"))
    error: str | None = Field(
        None, max_length=200, json_schema_extra=_label("对方回的错误", "Provider error"))
    """对方回调带着 ``error``（拒绝、要管理员批准）：只把这次尝试作废，不换令牌。"""


class DisconnectInput(BaseModel):
    """断开连接的入参。"""

    connection_id: str = Field(json_schema_extra=_label(
        "要断开的连接（断开后要重新连，撤不回）",
        "Connection to disconnect (you must reconnect afterwards; cannot be undone)"))


class CapabilityInput(BaseModel):
    """开关一类能力的入参。"""

    connection_id: str = Field(json_schema_extra=_label("连接", "Connection"))
    kind: Kind = Field(json_schema_extra=_label("哪一类", "Kind"))
    enabled: bool = Field(json_schema_extra=_label("打开", "Enabled"))


class SendCapabilityInput(CapabilityInput):
    """第二版对外段开着时开关一类能力的入参：种类里多了三种发送能力。"""

    kind: SendableKind = Field(  # type: ignore[assignment]
        json_schema_extra=_label("哪一类", "Kind"))


class PrimaryInput(BaseModel):
    """定正本的入参。"""

    kind: Literal["calendar", "todo", "contact"] = Field(
        json_schema_extra=_label("哪一类", "Kind"))
    connection_id: str | None = Field(
        None, json_schema_extra=_label("以哪个连接为准（留空用玄圃自己的）",
                                       "Primary connection (empty for built-in)"))


class SearchInput(BaseModel):
    """搜索设置的入参。"""

    enabled: bool = Field(json_schema_extra=_label("打开联网搜索", "Enable web search"))
    provider: Literal["search-model", "search-key"] | None = Field(
        None, json_schema_extra=_label("用哪一家搜索", "Search provider"))
    api_key: SecretStr | None = Field(
        None, min_length=1, json_schema_extra=_label("搜索服务的 API 密钥", "Search API key"))


class NoParams(BaseModel):
    """不带参数的查询。"""


_HTTP_ONLY = frozenset({"browser_hash", "error"})
"""只由 HTTP 回调带、不让主人在表单里填的字段。"""


def _without_browser_hash(form: FormSpec) -> FormSpec:
    """去掉 ``browser_hash``、``error`` 字段：它们由 HTTP 层的 Cookie 与回调带，不让主人填。"""
    return replace(form, fields=tuple(f for f in form.fields if f.name not in _HTTP_ONLY))


class _Handlers:
    """六条命令的处理函数；各服务与撤回登记处延迟取（组合时还没装好）。"""

    def __init__(self, flow: Provider[OAuthFlow], settings: Provider[ConnectionSettings],
                 undo: Provider[UndoRegistry]) -> None:
        """记下三个延迟取的依赖。"""
        self._flow = flow
        self._settings = settings
        self._undo = undo

    async def connect(self, scope: Scope, payload: BaseModel,
                      ctx: CommandContext) -> CommandResult:
        """发起授权，交回授权地址；还没生效，不带撤回。"""
        assert isinstance(payload, ConnectInput)
        kinds = frozenset(payload.capabilities) if payload.capabilities else None
        url = await self._flow().start(scope, payload.provider, kinds,
                                       browser_hash=payload.browser_hash)
        return CommandResult(ok=True, data={"authorize_url": url})

    async def complete(self, scope: Scope, payload: BaseModel,
                       ctx: CommandContext) -> CommandResult:
        """授权回调：尝试无效交回 ``ok=False``，不抛；带 ``error`` 的只把尝试作废。"""
        assert isinstance(payload, CompleteInput)
        if payload.error is not None:
            await self._flow().abandon(scope, payload.state)
            return CommandResult(ok=False, data={}, reason="对方没有授权，这次连接作废")
        try:
            done = await self._flow().complete(scope, payload.provider, code=payload.code,
                                               state=payload.state,
                                               browser_hash=payload.browser_hash)
        except AttemptInvalid as exc:
            return CommandResult(ok=False, data={}, reason=str(exc))
        return CommandResult(ok=True, data={
            "connection_id": done.connection_id, "created": done.created,
            "ask_primary": list(done.ask_primary)})

    async def disconnect(self, scope: Scope, payload: BaseModel,
                         ctx: CommandContext) -> CommandResult:
        """断开：撤销（尽力）、删本地；飞书没有撤销接口，提示主人自己去移除。"""
        assert isinstance(payload, DisconnectInput)
        done = await self._settings().disconnect(scope, payload.connection_id)
        data: dict[str, object] = {"provider": done.provider, "revoked": done.revoked}
        if not done.revoked and done.provider in NOTICES:
            data["notice"] = NOTICES[done.provider]
        return CommandResult(ok=True, data=data)

    async def set_capability(self, scope: Scope, payload: BaseModel,
                             ctx: CommandContext) -> CommandResult:
        """开关一类能力；没授权的类交回 ``needs_authorization``。"""
        assert isinstance(payload, CapabilityInput)
        try:
            old = await self._settings().set_capability(
                scope, payload.connection_id, payload.kind, payload.enabled)
        except NeedsAuthorization:
            return CommandResult(ok=False, data={"needs_authorization": True},
                                 reason=NEEDS_AUTH_REASON)
        verb = "打开" if payload.enabled else "关闭"
        handle = await self._undo().register(
            scope, command="connections.set_capability",
            inverse={"connection_id": payload.connection_id, "kind": payload.kind,
                     "enabled": old},
            summary=f"{verb}连接 {payload.connection_id} 的 {payload.kind} 能力")
        return CommandResult(ok=True, undo=handle, data={
            "connection_id": payload.connection_id, "kind": payload.kind,
            "enabled": payload.enabled, "previous": old})

    async def set_primary(self, scope: Scope, payload: BaseModel,
                          ctx: CommandContext) -> CommandResult:
        """定正本。"""
        assert isinstance(payload, PrimaryInput)
        old = await self._settings().set_primary(scope, payload.kind, payload.connection_id)
        handle = await self._undo().register(
            scope, command="connections.set_primary",
            inverse={"kind": payload.kind, "connection_id": old},
            summary=f"改「{payload.kind}」的正本")
        return CommandResult(ok=True, undo=handle, data={
            "kind": payload.kind, "connection_id": payload.connection_id, "previous": old})

    async def set_search(self, scope: Scope, payload: BaseModel,
                         ctx: CommandContext) -> CommandResult:
        """改搜索设置；撤回只回滚选用，不带密钥；用搜索密钥却没填过交回 ``ok=False``。"""
        assert isinstance(payload, SearchInput)
        key = None if payload.api_key is None else payload.api_key.get_secret_value()
        try:
            old = await self._settings().set_search(scope, enabled=payload.enabled,
                                                    provider=payload.provider, api_key=key)
        except SearchSettingsInvalid as exc:
            return CommandResult(ok=False, data={}, reason=str(exc))
        handle = await self._undo().register(
            scope, command="connections.set_search",
            inverse={"enabled": old.enabled, "provider": old.provider},
            summary="改联网搜索的设置")
        return CommandResult(ok=True, undo=handle,
                             data=await self._settings().search_view(scope))


def _spec(name: str, model: type[BaseModel], handler: object, form: FormSpec, *,
          change: Literal["create", "modify", "delete"], title: dict[str, str],
          undoable: bool, grant: bool, target_field: str | None = None) -> CommandSpec:
    """拼一条命令：效应恒为 ``OWNER_DOMAIN``，碰到的受保护对象按 ``grant`` 定。"""
    return CommandSpec(
        name=name, input_model=model, handler=handler,  # type: ignore[arg-type]
        form=form, effect=EffectClass.OWNER_DOMAIN, change=change, title=title,
        touches=frozenset({"grant", "setting"}) if grant else frozenset({"setting"}),
        target_field=target_field, undoable=undoable)


def command_specs(*, flow: Provider[OAuthFlow], settings: Provider[ConnectionSettings],
                  undo: Provider[UndoRegistry], sending: bool = False) -> list[CommandSpec]:
    """六条命令；各服务与撤回登记处延迟取（组合时还没装好）。

    ``sending``：第二版对外段生效时为真，连接与开关能力的入参多出三种发送能力；为假时入参与表单
    逐字同第一版。
    """
    h = _Handlers(flow, settings, undo)
    connect_model = SendConnectInput if sending else ConnectInput
    capability_model = SendCapabilityInput if sending else CapabilityInput
    return [
        _spec("connections.connect", connect_model, h.connect,
              _without_browser_hash(form_from_model(connect_model, section=SECTION)),
              change="create", title={"zh": "连接一家外部服务", "en": "Connect a service"},
              undoable=False, grant=True),
        _spec("connections.complete", CompleteInput, h.complete,
              _without_browser_hash(form_from_model(CompleteInput, section=SECTION)),
              change="create", title={"zh": "完成授权", "en": "Complete authorization"},
              undoable=False, grant=True),
        _spec("connections.disconnect", DisconnectInput, h.disconnect,
              form_from_model(DisconnectInput, section=SECTION),
              change="delete", title={"zh": "断开连接", "en": "Disconnect"},
              undoable=False, grant=True, target_field="connection_id"),
        _spec("connections.set_capability", capability_model, h.set_capability,
              form_from_model(capability_model, section=SECTION),
              change="modify", title={"zh": "开关一类能力", "en": "Toggle a capability"},
              undoable=True, grant=False, target_field="connection_id"),
        _spec("connections.set_primary", PrimaryInput, h.set_primary,
              form_from_model(PrimaryInput, section=SECTION),
              change="modify", title={"zh": "选择以哪家为准", "en": "Choose the primary"},
              undoable=True, grant=False),
        _spec("connections.set_search", SearchInput, h.set_search,
              form_from_model(SearchInput, section=SECTION),
              change="modify", title={"zh": "联网搜索设置", "en": "Web search settings"},
              undoable=True, grant=False),
    ]


def query_specs(*, settings: Provider[ConnectionSettings]) -> list[QuerySpec]:
    """一条查询：连接总览（不含密钥）。"""

    async def listing(scope: Scope, params: BaseModel) -> dict[str, object]:
        """总览。"""
        return await settings().overview(scope)

    return [QuerySpec(name="connections.list", params_model=NoParams, handler=listing)]
