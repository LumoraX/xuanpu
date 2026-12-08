"""主人线设置命令的入参模型；字段文案中英齐，「更多」表单由它们导出。"""

from __future__ import annotations

import json
from typing import TYPE_CHECKING, Any, Literal

from pydantic import BaseModel, Field, SecretStr, field_validator

if TYPE_CHECKING:
    from pydantic import JsonValue


def _label(zh: str, en: str) -> dict[str, JsonValue]:
    """字段文案：中英两种都给全。"""
    return {"label": {"zh": zh, "en": en}}


class UpdateProfileInput(BaseModel):
    """改资料：至少给一项。"""

    display_name: str | None = Field(
        default=None, min_length=1, max_length=80,
        json_schema_extra=_label("称呼", "Display name"))
    locale: str | None = Field(default=None, json_schema_extra=_label("语言", "Language"))
    timezone: str | None = Field(default=None, json_schema_extra=_label("时区", "Time zone"))


class UpdatePreferencesInput(BaseModel):
    """改偏好：至少给一项。"""

    skin: str | None = Field(default=None, json_schema_extra=_label("界面皮肤", "Skin"))
    tianyan: bool | None = Field(default=None, json_schema_extra=_label("天眼", "Tianyan"))
    skin_prefs: dict[str, Any] | None = Field(
        default=None, json_schema_extra=_label("皮肤偏好", "Skin preferences"))

    @field_validator("skin_prefs", mode="before")
    @classmethod
    def _parse_skin_prefs_json(cls, value: Any) -> Any:
        """手动表单以 JSON 文本提交 ``skin_prefs`` 时自动解析为字典；空串视为未改。"""
        if isinstance(value, str):
            text = value.strip()
            if not text:
                return None
            parsed = json.loads(text)
            if not isinstance(parsed, dict):
                raise ValueError("skin_prefs 必须是 JSON 对象")
            return parsed
        return value


class ChangePasswordInput(BaseModel):
    """改口令。"""

    current_password: SecretStr = Field(json_schema_extra=_label("当前口令", "Current password"))
    new_password: SecretStr = Field(json_schema_extra=_label("新口令", "New password"))


class RemoveLoginMethodInput(BaseModel):
    """摘掉一种登录方式；没给标识时这种方式只有一个才删。"""

    kind: Literal["password", "google", "feishu"] = Field(
        json_schema_extra=_label("登录方式", "Login method"))
    subject: str | None = Field(default=None, json_schema_extra=_label("标识", "Identifier"))


class EmptyInput(BaseModel):
    """没有入参。"""


class DeleteAccountInput(BaseModel):
    """注销账号：要再填一遍邮箱（没有邮箱的填主人 id）。"""

    email_confirmation: str = Field(
        json_schema_extra=_label("再输入一遍邮箱以确认", "Type your email to confirm"))
