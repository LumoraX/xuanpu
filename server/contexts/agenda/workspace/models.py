"""个人工作台的严格领域输入与事务快照。"""

from __future__ import annotations

import hashlib
import json
import re
from dataclasses import dataclass, field
from datetime import date
from typing import Annotated, Any, Literal
from zoneinfo import ZoneInfo, ZoneInfoNotFoundError

from pydantic import (
    BaseModel,
    ConfigDict,
    Field,
    HttpUrl,
    TypeAdapter,
    ValidationError,
    field_validator,
    model_validator,
)

from server.contexts.agenda.reminders.models import default_channels
from server.kernel.errors import InvalidRequestError

Name = Annotated[str, Field(min_length=1, max_length=255, pattern=r"\S")]
Title = Annotated[str, Field(min_length=1, max_length=500, pattern=r"\S")]
Identifier = Annotated[str, Field(min_length=1, max_length=128)]
Timestamp = Annotated[float, Field(ge=0, le=253402300799, allow_inf_nan=False)]
KINDS = ("folder", "file", "matter", "todo", "event", "skill")
MAX_FILE_BYTES = 20 * 1024 * 1024
MAX_FILE_REFERENCES = 40
MAX_SOURCE_QUOTE_LENGTH = 2000
MAX_PROJECT_TODO_LISTS = 20
MAX_STAGE_SKINS = 32
MAX_STAGE_PREFS_BYTES = 4096
STAGE_SKIN_ID = re.compile(r"[A-Za-z0-9:._-]{1,200}")
QUOTA_BYTES = 1024 * 1024 * 1024


class StrictModel(BaseModel):
    """不转换类型，不容许未知字段。"""

    model_config = ConfigDict(extra="forbid", strict=True)


class FolderData(StrictModel):
    """安全显示名称与可选父目录。"""

    name: Name
    parent_id: Identifier | None = None

    @field_validator("name")
    @classmethod
    def safe_name(cls, value: str) -> str:
        """名字不允许路径、控制字符、首尾空白或特殊目录。"""
        if (
            value != value.strip()
            or value in (".", "..")
            or re.search(r"[/\\\x00-\x1f\x7f]", value)
        ):
            raise ValueError("名称不能包含路径、控制字符或首尾空白")
        return value


class FileReference(StrictModel):
    """文件正文一处引用的目标与 UTF-16 位置。"""

    kind: Literal["file", "person", "matter", "organization", "todo"]
    id: str = Field(min_length=1, max_length=128, pattern=r"^[A-Za-z0-9_.:-]+$")
    start: int = Field(ge=0, le=MAX_FILE_BYTES)
    end: int = Field(ge=1, le=MAX_FILE_BYTES)


FileReferences = Annotated[list[FileReference], Field(max_length=MAX_FILE_REFERENCES)]


class FileData(FolderData):
    """文件元数据；内容派生字段只由上传流程设置。"""

    document_date: str | None = None
    matter_id: Identifier | None = None
    butler_delivery_id: Identifier | None = None
    butler_organize: bool = False
    person_ids: list[Identifier] = Field(default_factory=list, max_length=30)
    references: FileReferences = Field(default_factory=list)
    todo_list_matter_ids: list[Identifier] = Field(default_factory=list, max_length=MAX_PROJECT_TODO_LISTS)
    tags: list[Annotated[str, Field(min_length=1, max_length=64)]] = Field(
        default_factory=list, max_length=30
    )
    mime_type: str = Field(
        default="application/octet-stream",
        max_length=127,
        pattern=r"^[a-zA-Z0-9!#$&^_.+\-]+/[a-zA-Z0-9!#$&^_.+\-]+$",
    )
    size: int = Field(default=0, ge=0, le=MAX_FILE_BYTES)
    current_revision: int = Field(default=0, ge=0)
    source_url: str | None = Field(default=None, max_length=4096)
    input_kind: Literal["attachment"] | None = None

    @field_validator("document_date")
    @classmethod
    def valid_document_date(cls, value: str | None) -> str:
        """归属日期使用完整日历日期，显式设置时须提供有效值。"""
        if value is None or not re.fullmatch(r"[0-9]{4}-[0-9]{2}-[0-9]{2}", value):
            raise ValueError("归属日期须使用 YYYY-MM-DD 格式")
        try:
            date.fromisoformat(value)
        except ValueError as exc:
            raise ValueError("归属日期须为有效的日历日期") from exc
        return value

    @field_validator("source_url")
    @classmethod
    def https_reference(cls, value: str | None) -> str | None:
        """链接仅保存外部 HTTPS 引用，服务端从不抓取。"""
        if value is not None:
            parsed = TypeAdapter(HttpUrl).validate_python(value)
            if (
                parsed.scheme != "https"
                or not parsed.host
                or parsed.username
                or parsed.password
                or re.search(r"[\x00-\x20\x7f]", value)
            ):
                raise ValueError("仅支持不含凭据的 HTTPS 文件链接")
        return value

    @field_validator("person_ids")
    @classmethod
    def unique_person_ids(cls, value: list[str]) -> list[str]:
        """保留文档的明确人物关联，拒绝重复标识以避免图谱产生重复边。"""
        if len(value) != len(set(value)):
            raise ValueError("人物关联不能重复")
        return value


class MatterData(StrictModel):
    """事项是本人工作关联的中心。"""

    title: Title
    description: str = Field(default="", max_length=20000)
    status: Literal["active", "completed", "archived"] = "active"


class TodoFields(StrictModel):
    """待办的可编辑正文、时间与关联对象。"""

    title: Title
    description: str = Field(default="", max_length=20000)
    start_at: Timestamp | None = None
    due_at: Timestamp | None = None
    matter_id: Identifier | None = None
    person_ids: list[Identifier] = Field(default_factory=list, max_length=30)

    @model_validator(mode="after")
    def valid_associations_and_times(self) -> TodoFields:
        """检查起止顺序及重复人物。"""
        if self.start_at is not None and self.due_at is not None and self.start_at > self.due_at:
            raise ValueError("截止时间不能早于开始时间")
        if len(self.person_ids) != len(set(self.person_ids)):
            raise ValueError("人物关联不能重复")
        return self


class FileSourceRange(StrictModel):
    """原文中由 UTF-16 边界确定的一段非空范围。"""

    start: int = Field(ge=0, le=MAX_FILE_BYTES)
    end: int = Field(ge=1, le=MAX_FILE_BYTES)

    @model_validator(mode="after")
    def bounded_range(self) -> FileSourceRange:
        """范围不为空且不能超过可保存的原文长度。"""
        if not 0 < self.end - self.start <= MAX_SOURCE_QUOTE_LENGTH:
            raise ValueError(f"原文范围须为 1 到 {MAX_SOURCE_QUOTE_LENGTH} 个 UTF-16 代码单元")
        return self


class FileSourceAnchor(FileSourceRange):
    """源版本和范围确定后，由服务器提取的原文。"""

    quote: str = Field(min_length=1, max_length=MAX_SOURCE_QUOTE_LENGTH)
    origin_unique: bool = False


class FileTodoInput(TodoFields):
    """直接从文件录入待办，可要求来源仍是编辑器中保存的版本。"""

    request_id: str = Field(min_length=1, max_length=128, pattern=r"\S")
    source_revision: int | None = Field(default=None, ge=1)
    source_anchor: FileSourceRange | None = None

    @model_validator(mode="after")
    def anchor_uses_revision(self) -> FileTodoInput:
        """使用明确版本中的位置，避免将旧选区落在新正文。"""
        if self.source_anchor is not None and self.source_revision is None:
            raise ValueError("原文范围需要指定来源文件版本")
        return self


class TodoData(TodoFields):
    """待办记录的状态、不可变来源和管家补充内容。"""

    status: Literal["open", "done"] = "open"
    source_file_id: Identifier | None = None
    source_file_revision: int | None = Field(default=None, ge=1)
    source_anchor: FileSourceAnchor | None = None
    butler_context: str | None = Field(default=None, max_length=3000)

    @model_validator(mode="after")
    def complete_source(self) -> TodoData:
        """来源标识与不可变文件版本必须成对保存。"""
        if (self.source_file_id is None) != (self.source_file_revision is None):
            raise ValueError("待办来源需要文件及其版本")
        if self.source_anchor is not None and self.source_file_revision is None:
            raise ValueError("原文范围需要指定来源文件版本")
        return self


class EventData(StrictModel):
    """日程采用 UTC 秒，时区仅决定显示方式。"""

    title: Title
    description: str = Field(default="", max_length=20000)
    start_at: Timestamp
    end_at: Timestamp
    timezone: str = "Asia/Shanghai"
    matter_id: Identifier | None = None

    @field_validator("timezone")
    @classmethod
    def valid_timezone(cls, value: str) -> str:
        """只接受系统时区库中的名称。"""
        return timezone_name(value)

    @model_validator(mode="after")
    def chronological(self) -> EventData:
        """结束时间必须晚于开始时间。"""
        if self.end_at <= self.start_at:
            raise ValueError("结束时间必须晚于开始时间")
        return self


class SkillData(StrictModel):
    """个人技能是有界提示说明，不包含执行权限。"""

    title: Title
    description: str = Field(default="", max_length=20000)
    instructions: str = Field(min_length=1, max_length=30000, pattern=r"\S")
    enabled: bool = True


class QuietHours(StrictModel):
    """按本人时区解释的免打扰窗口，允许跨午夜。"""

    enabled: bool = False
    start: str = Field(default="22:00", pattern=r"^(?:[01]\d|2[0-3]):[0-5]\d$")
    end: str = Field(default="08:00", pattern=r"^(?:[01]\d|2[0-3]):[0-5]\d$")


class IgnoredCheckType(StrictModel):
    """本人忽略的检查类型及可空的 UTC 恢复时间。"""

    type: str = Field(min_length=1, max_length=128, pattern=r"\S")
    until: Timestamp | None = None


class ProactiveChecksSettings(StrictModel):
    """主动检查开关、免打扰与个人忽略规则。"""

    enabled: bool = True
    quiet_hours: QuietHours = Field(default_factory=QuietHours)
    ignored_types: list[IgnoredCheckType] = Field(default_factory=list, max_length=100)


class SettingsData(StrictModel):
    """个人助手偏好，不覆盖平台授权规则。"""

    assistant_name: str = Field(default="玄圃助手", min_length=1, max_length=80, pattern=r"\S")
    user_title: str = Field(default="", max_length=80)
    style: str = Field(default="简洁、清晰", min_length=1, max_length=1000, pattern=r"\S")
    timezone: str = "Asia/Shanghai"
    auto_execute_personal: bool = True
    proactive_checks: ProactiveChecksSettings = Field(default_factory=ProactiveChecksSettings)
    proactive_channels: list[Literal["inbox", "feishu"]] = Field(default_factory=default_channels)
    # 舞台皮肤：选哪个画法（空为默认小院）、普通还是天眼视图、各皮肤自己的设置
    stage_skin: str | None = Field(default=None, min_length=1, max_length=200, pattern=r"^[A-Za-z0-9:._-]+$")
    stage_mode: Literal["normal", "dev"] = "normal"
    stage_prefs: dict[str, dict[str, Any]] = Field(default_factory=dict)

    @field_validator("stage_prefs")
    @classmethod
    def bounded_stage_prefs(cls, value: dict[str, dict[str, Any]]) -> dict[str, dict[str, Any]]:
        """每个皮肤一份小设置：最多 32 个皮肤，每份序列化后不超过 4 KB。"""
        if len(value) > MAX_STAGE_SKINS:
            raise ValueError("皮肤设置太多")
        for key, prefs in value.items():
            if not STAGE_SKIN_ID.fullmatch(key):
                raise ValueError("皮肤标识无效")
            if len(json.dumps(prefs, ensure_ascii=False).encode()) > MAX_STAGE_PREFS_BYTES:
                raise ValueError("单个皮肤的设置不能超过 4 KB")
        return value

    @field_validator("proactive_channels")
    @classmethod
    def valid_proactive_channels(
        cls, value: list[Literal["inbox", "feishu"]]
    ) -> list[Literal["inbox", "feishu"]]:
        """核心通知必选，外部出口只能由本人明确开启。"""
        if "inbox" not in value or len(value) != len(set(value)):
            raise ValueError("必须包含站内信且渠道不能重复")
        return value

    @field_validator("timezone")
    @classmethod
    def valid_timezone(cls, value: str) -> str:
        """设置与日程共用时区规则。"""
        return timezone_name(value)


class MessageInput(StrictModel):
    """服务内部可写角色，HTTP 不直接暴露助手角色入口。"""

    role: Literal["user", "assistant"]
    text: str = Field(min_length=1, max_length=50000, pattern=r"\S")
    attachments: list[Identifier] = Field(default_factory=list, max_length=20)
    matter_id: Identifier | None = None


def timezone_name(value: str) -> str:
    """验证时区且返回原名称。"""
    try:
        if value == "Factory":
            raise ValueError("占位时区不能用于个人工作台")
        ZoneInfo(value)
    except (ValueError, ZoneInfoNotFoundError) as exc:
        raise ValueError("时区无效") from exc
    return value


def validate_data(kind: str, data: dict[str, Any]) -> dict[str, Any]:
    """选择独立领域模型，未知类型和字段均拒绝。"""
    models: dict[str, type[BaseModel]] = {
        "folder": FolderData,
        "file": FileData,
        "matter": MatterData,
        "todo": TodoData,
        "event": EventData,
        "skill": SkillData,
    }
    if kind not in models:
        raise InvalidRequestError("工作台记录类型无效")
    try:
        checked = models[kind].model_validate(data).model_dump()
        if kind == "file":
            # 可选属性缺省时，保持旧创建请求的序列化形态和幂等指纹。
            for name in (
                "references", "todo_list_matter_ids", "butler_delivery_id",
                "butler_organize", "input_kind", "document_date",
            ):
                if not checked[name]:
                    del checked[name]
        if kind == "todo":
            # 新增的空值不影响旧待办、建议回执和创建重试的形态。
            for name in (
                "start_at", "person_ids", "source_file_id", "source_file_revision", "source_anchor", "butler_context",
            ):
                if checked[name] is None or checked[name] == []:
                    del checked[name]
        return checked
    except ValidationError as exc:
        raise InvalidRequestError(
            "工作台字段无效：" + "; ".join(str(e["msg"]) for e in exc.errors())
        ) from exc


def fingerprint(value: Any) -> str:
    """用稳定摘要保留请求身份，不在审计中写正文。"""
    return hashlib.sha256(
        json.dumps(value, sort_keys=True, ensure_ascii=False).encode()
    ).hexdigest()


@dataclass
class WorkspaceState:
    """单个员工的事务快照；附件字节始终在对象存储。"""

    items: dict[str, dict[str, Any]] = field(default_factory=dict)
    versions: dict[str, list[dict[str, Any]]] = field(default_factory=dict)
    settings: dict[str, Any] = field(
        default_factory=lambda: {**SettingsData().model_dump(), "version": 1}
    )
    requests: dict[str, dict[str, Any]] = field(default_factory=dict)
    next_message_id: int = 1
    messages: list[dict[str, Any]] = field(default_factory=list)
    audits: list[dict[str, Any]] = field(default_factory=list)
    checks: dict[str, dict[str, Any]] = field(default_factory=dict)
    followups: dict[str, dict[str, Any]] = field(default_factory=dict)
    scan_state: dict[str, Any] = field(default_factory=dict)
    pending_notifications: list[dict[str, Any]] = field(default_factory=list)
    pending_reminders: list[dict[str, Any]] = field(default_factory=list)
    pending_reminder_actors: dict[str, str] = field(default_factory=dict)
    pending_reminder_cancellations: list[str] = field(default_factory=list)
    work_tasks: dict[str, dict[str, Any]] = field(default_factory=dict)
    work_task_events: list[dict[str, Any]] = field(default_factory=list)
    task_grants: dict[str, dict[str, Any]] = field(default_factory=dict)
    task_dispatch: dict[str, dict[str, Any]] = field(default_factory=dict)
    task_attempts: dict[str, dict[str, Any]] = field(default_factory=dict)
    task_reservations: dict[str, dict[str, Any]] = field(default_factory=dict)
    task_effects: dict[str, dict[str, Any]] = field(default_factory=dict)
    task_definitions: dict[str, dict[str, Any]] = field(default_factory=dict)
    task_definition_versions: dict[str, dict[str, Any]] = field(default_factory=dict)
    task_occurrences: dict[str, dict[str, Any]] = field(default_factory=dict)
    task_domain_events: dict[str, dict[str, Any]] = field(default_factory=dict)
    task_event_deliveries: dict[str, dict[str, Any]] = field(default_factory=dict)
    transaction_at: float | None = None
    execution_active: list[dict[str, Any]] = field(default_factory=list)
    tenant_reserved: int = 0
    employee_reserved: int = 0
