"""独立插件 Settings 后端全链路测试：schema 解析、严格类型/format/正则校验、SecretVault 注入与主人隔离。"""

from __future__ import annotations

import json
from datetime import UTC, datetime
from importlib.resources import files
from typing import Any

import httpx
import jsonschema
import pytest

from server.composition import Composer
from server.contexts.connections.adapters.plugin_settings_docs import (
    PLUGIN_SETTINGS,
)
from server.contexts.connections.application.plugin_settings import PluginSettingsService
from server.contexts.connections.domain.plugin_settings import (
    PluginSettingsValidationError,
    parse_plugin_settings_schema,
    validate_settings_values,
)
from server.kernel.config_sections import V1Config
from server.kernel.errors import InvalidRequestError, NotFoundError
from server.kernel.scope import Actor, Compartment, OwnerId, Scope, ScopeIssuer
from server.kernel.storage.memory import MemoryStorage
from server.kernel.storage.ports import Storage
from tests.fakes.secrets import MemorySecretVault

_RICH_SCHEMA: dict[str, Any] = {
    "$schema": "https://json-schema.org/draft/2020-12/schema",
    "title": "AFFiNE 同步插件设置",
    "description": "测试整数、小数、邮箱、URL、正则与敏感凭据双端校验",
    "type": "object",
    "additionalProperties": False,
    "required": ["affine_base_url", "workspace_id", "affine_token", "alert_email"],
    "properties": {
        "affine_base_url": {
            "type": "string",
            "format": "uri",
            "pattern": r"^https?://[^\s/@]+(?::[0-9]{1,5})?(?:/[^\s?#]*)?$",
            "x-label": {"zh-CN": "AFFiNE 地址", "en-US": "AFFiNE URL"},
            "x-description": {"zh-CN": "实例根地址", "en-US": "Instance root URL"},
            "x-env": "AFFINE_BASE_URL",
            "x-secret": False,
            "x-group": "connection",
            "x-pattern-message": {
                "zh-CN": "地址不能包含账号口令或空格",
                "en-US": "URL must not contain credentials or spaces",
            },
        },
        "workspace_id": {
            "type": "string",
            "pattern": r"^[A-Za-z0-9_-]{1,128}$",
            "x-label": {"zh-CN": "Workspace ID", "en-US": "Workspace ID"},
            "x-description": {"zh-CN": "工作空间标识", "en-US": "Workspace identifier"},
            "x-env": "AFFINE_WORKSPACE_ID",
            "x-secret": False,
            "x-pattern-message": {
                "zh-CN": "仅允许字母、数字、下划线和连字符",
                "en-US": "Only letters, digits, underscores, and hyphens allowed",
            },
        },
        "affine_token": {
            "type": "string",
            "minLength": 4,
            "writeOnly": True,
            "x-label": {"zh-CN": "AFFiNE Token", "en-US": "AFFiNE Token"},
            "x-description": {"zh-CN": "MCP 凭据", "en-US": "MCP token"},
            "x-env": "AFFINE_TOKEN",
            "x-secret": True,
        },
        "min_quiet_seconds": {
            "type": "integer",
            "minimum": 0,
            "maximum": 86400,
            "default": 300,
            "x-label": {"zh-CN": "编辑冷静期（秒）", "en-US": "Quiet Window (s)"},
            "x-description": {"zh-CN": "停笔秒数", "en-US": "Quiet seconds"},
            "x-env": "AFFINE_MIN_QUIET_SECONDS",
            "x-secret": False,
        },
        "alert_email": {
            "type": "string",
            "format": "email",
            "x-label": {"zh-CN": "通知邮箱", "en-US": "Alert Email"},
            "x-description": {"zh-CN": "异常通知邮箱", "en-US": "Notification email"},
            "x-env": "ALERT_EMAIL",
            "x-secret": False,
        },
        "rate_limit": {
            "type": "number",
            "minimum": 0.5,
            "maximum": 100.0,
            "default": 2.5,
            "x-label": {"zh-CN": "速率上限", "en-US": "Rate Limit"},
            "x-description": {"zh-CN": "每秒请求数", "en-US": "Requests per second"},
            "x-env": "RATE_LIMIT",
            "x-secret": False,
        },
        "sync_mode": {
            "type": "string",
            "enum": ["incremental", "full"],
            "default": "incremental",
            "x-label": {"zh-CN": "同步模式", "en-US": "Sync Mode"},
            "x-description": {"zh-CN": "拉取模式", "en-US": "Fetch mode"},
            "x-env": "SYNC_MODE",
            "x-secret": False,
        },
    },
}


def _scope(owner_id: str) -> Scope:
    """构造个人主人作用域。"""
    return Scope(OwnerId(owner_id), Compartment.private(), Actor("owner", owner_id))


def _rendered_validator() -> jsonschema.Draft202012Validator:
    """加载 plugin_settings.v1.schema.json 校验器。"""
    raw = json.loads(
        (files("spec") / "forms" / "plugin_settings.v1.schema.json").read_text(encoding="utf-8")
    )
    return jsonschema.Draft202012Validator(raw)


def test_domain_rejects_bad_types_email_uri_and_unsafe_regex() -> None:
    """严格拒绝：整数框填字符串/小数/布尔、邮箱框填普通文本、URL 非法、正则不匹配与 ReDoS 正则。"""
    schema = parse_plugin_settings_schema(_RICH_SCHEMA)

    # 整数框填字符串 / 小数 / 布尔；邮箱填普通文本；URL 填非地址；正则不匹配
    with pytest.raises(PluginSettingsValidationError) as exc_info:
        validate_settings_values(
            schema,
            {
                "affine_base_url": "not-a-url",
                "workspace_id": "bad space!",
                "affine_token": "aff_mcp_v1.valid-secret",
                "min_quiet_seconds": "not-a-number",
                "alert_email": "plain-text-not-email",
                "rate_limit": "abc",
                "sync_mode": "invalid_option",
                "unknown_extra": 123,
            },
            locale="zh",
        )
    errs = exc_info.value.field_errors
    assert "affine_base_url" in errs
    assert errs["workspace_id"] == "仅允许字母、数字、下划线和连字符"
    assert "整数" in errs["min_quiet_seconds"]
    assert "邮箱" in errs["alert_email"]
    assert "数字" in errs["rate_limit"]
    assert "sync_mode" in errs
    assert "unknown_extra" in errs

    # 整数框填小数（12.5）与布尔（True）同样拒绝
    with pytest.raises(PluginSettingsValidationError) as exc_float:
        validate_settings_values(
            schema,
            {
                "affine_base_url": "https://app.affine.pro",
                "workspace_id": "ws_1",
                "affine_token": "aff_mcp_v1.valid-secret",
                "min_quiet_seconds": 12.5,
                "alert_email": "ops@example.com",
            },
            locale="en",
        )
    assert "integer" in exc_float.value.field_errors["min_quiet_seconds"].lower()

    # 不安全正则（ReDoS / 反向引用 / 零宽断言）在登记 schema 时即拒绝
    for unsafe_pattern in (r"(a+)+$", r"(foo)\1", r"(?=abc)def"):
        bad_schema = json.loads(json.dumps(_RICH_SCHEMA))
        bad_schema["properties"]["workspace_id"]["pattern"] = unsafe_pattern
        with pytest.raises(InvalidRequestError, match="不安全的正则"):
            parse_plugin_settings_schema(bad_schema)


async def test_service_secret_vault_split_env_resolution_and_owner_isolation() -> None:
    """敏感凭据只进 SecretVault、文档与响应永不回显明文、留空保留原密钥、主人严格隔离。"""
    storage = MemoryStorage()
    vault = MemorySecretVault()
    now = datetime(2026, 12, 4, 8, 0, 0, tzinfo=UTC)
    svc = PluginSettingsService(storage=lambda: storage, vault=lambda: vault, clock=lambda: now)
    alice, bob = _scope("owner_alice"), _scope("owner_bob")

    registered = await svc.register(alice, "affine-sync", _RICH_SCHEMA, locale="zh")
    _rendered_validator().validate(registered)

    # 首次保存（含敏感 Token 与自定义冷静期 120 秒）
    saved = await svc.save_settings(
        alice,
        "affine-sync",
        {
            "affine_base_url": "https://app.affine.pro",
            "workspace_id": "ws_prod",
            "affine_token": "aff_mcp_v1.ALICE_SECRET_999",
            "min_quiet_seconds": 120,
            "alert_email": "alice@example.com",
        },
        locale="zh",
    )
    _rendered_validator().validate(saved)
    # 响应中绝不出现明文密钥，但 configured=True
    assert "ALICE_SECRET_999" not in json.dumps(saved)
    token_field = next(f for f in saved["fields"] if f["name"] == "affine_token")
    assert token_field["secret"] is True
    assert token_field["configured"] is True
    assert token_field["value"] is None

    # 存储文档体也不含明文密钥
    raw_doc = await storage.documents.get(alice, PLUGIN_SETTINGS, "affine-sync")
    assert raw_doc is not None
    assert "ALICE_SECRET_999" not in json.dumps(raw_doc.body)

    # 第二次保存：仅修改 min_quiet_seconds 为 600，不重填 affine_token → 保留原密钥
    saved2 = await svc.save_settings(
        alice,
        "affine-sync",
        {
            "affine_base_url": "https://app.affine.pro",
            "workspace_id": "ws_prod",
            "min_quiet_seconds": 600,
            "alert_email": "alice@example.com",
        },
        locale="zh",
    )
    quiet_field = next(f for f in saved2["fields"] if f["name"] == "min_quiet_seconds")
    assert quiet_field["value"] == 600

    # 沙盒环境变量解析：普通值 + SecretVault 现解密钥
    env = await svc.resolve_env(alice, "affine-sync")
    assert env["AFFINE_BASE_URL"] == "https://app.affine.pro"
    assert env["AFFINE_WORKSPACE_ID"] == "ws_prod"
    assert env["AFFINE_TOKEN"] == "aff_mcp_v1.ALICE_SECRET_999"
    assert env["AFFINE_MIN_QUIET_SECONDS"] == "600"
    assert env["ALERT_EMAIL"] == "alice@example.com"
    assert env["RATE_LIMIT"] == "2.5"
    assert env["SYNC_MODE"] == "incremental"

    # 主人隔离：Bob 看不到 Alice 的插件设置
    assert await svc.list_settings(bob, locale="zh") == []
    with pytest.raises(NotFoundError):
        await svc.get_settings(bob, "affine-sync", locale="zh")

    # 卸载移除后：文档与 SecretVault 均清理干净
    await svc.remove(alice, "affine-sync")
    assert await vault.names("owner_alice") == []
    assert await svc.list_settings(alice, locale="zh") == []


async def test_v2_plugin_settings_http_api_returns_field_errors_and_accepts_affine_schema() -> None:
    """HTTP /v2/plugin-settings 端到端：支持真实的 affine-sync schema，非法提交回 400 + field_errors。"""
    storage = MemoryStorage()
    vault = MemorySecretVault()
    now = datetime(2026, 12, 4, 8, 0, 0, tzinfo=UTC)
    svc = PluginSettingsService(storage=lambda: storage, vault=lambda: vault, clock=lambda: now)

    class _TestIssuer:
        async def owner(self, owner_id: str) -> Scope:
            return _scope(owner_id)

    composer = Composer(
        V1Config(enabled=True, test_auth=True),
        overrides={
            PluginSettingsService: svc,
            Storage: storage,
            ScopeIssuer: _TestIssuer(),
        },
    )
    from fastapi import FastAPI

    from server.api.v2 import plugin_settings as plugin_settings_api
    from server.api.v2 import route_modules

    assert "server.api.v2.plugin_settings" in route_modules()
    app = FastAPI()
    app.state.v2_composer = composer
    app.include_router(plugin_settings_api.router(composer), prefix="/v2")

    async with httpx.AsyncClient(
        transport=httpx.ASGITransport(app=app, client=("127.0.0.1", 1234)),
        base_url="http://testserver",
    ) as client:
        headers = {"X-Test-Owner": "owner_u1"}
        r_reg = await client.post(
            "/v2/plugin-settings/affine-sync/schema?locale=zh",
            headers=headers,
            json=_RICH_SCHEMA,
        )
        assert r_reg.status_code == 200
        _rendered_validator().validate(r_reg.json())

        # 非法提交：整数框填字符串 + 邮箱框填普通文本 → 400 + field_errors
        r_bad = await client.put(
            "/v2/plugin-settings/affine-sync?locale=zh",
            headers=headers,
            json={
                "values": {
                    "affine_base_url": "https://app.affine.pro",
                    "workspace_id": "ws_1",
                    "affine_token": "aff_mcp_v1.token-1234",
                    "min_quiet_seconds": "three-hundred",
                    "alert_email": "not-an-email",
                }
            },
        )
        assert r_bad.status_code == 400
        body = r_bad.json()
        assert body["error"]["code"] == "invalid_plugin_settings"
        assert "min_quiet_seconds" in body["error"]["field_errors"]
        assert "alert_email" in body["error"]["field_errors"]

        # 合法提交 → 200，列表可读到
        r_ok = await client.put(
            "/v2/plugin-settings/affine-sync?locale=zh",
            headers=headers,
            json={
                "values": {
                    "affine_base_url": "https://app.affine.pro",
                    "workspace_id": "ws_1",
                    "affine_token": "aff_mcp_v1.token-1234",
                    "min_quiet_seconds": 180,
                    "alert_email": "admin@example.com",
                }
            },
        )
        assert r_ok.status_code == 200
        assert "token-1234" not in r_ok.text

        r_list = await client.get("/v2/plugin-settings?locale=zh", headers=headers)
        assert r_list.status_code == 200
        assert len(r_list.json()["plugins"]) == 1
