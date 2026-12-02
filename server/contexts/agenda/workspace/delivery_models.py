"""管家整理的来源、请求与公开状态约定。"""

from __future__ import annotations

from typing import Annotated, Any

from pydantic import BaseModel, ConfigDict, Field, model_validator

from server.contexts.agenda.workspace.models import (
    FileSourceRange,  # noqa: TC001 —— Pydantic 运行时解析
)

DELIVERY_ROUTE_PREFIX = "butler-delivery:"
DELIVERY_SOURCE_KEY = "butler_delivery_source"
DELIVERY_MAX_SOURCE_TEXT = 6_000
DELIVERY_MAX_REPORT = 24_000
DeliveryId = Annotated[str, Field(min_length=1, max_length=80, pattern=r"^[a-zA-Z0-9_.:-]+$")]


class DeliveryFileSource(BaseModel):
    """文件来源绑定确定的版本，可选正文选区。"""

    model_config = ConfigDict(extra="forbid", strict=True)
    file_id: DeliveryId
    revision: int = Field(ge=0, le=1000)
    source_anchor: FileSourceRange | None = None

    @model_validator(mode="after")
    def check_selection(self) -> DeliveryFileSource:
        """没有正本的外部资料链接不能携带正文范围。"""
        if self.source_anchor is not None and self.revision == 0:
            raise ValueError("文件选区须来自可读取的正本")
        return self


class DeliveryMessageSource(BaseModel):
    """只使用本人已保存且仍可见的对话原句。"""

    model_config = ConfigDict(extra="forbid", strict=True)
    message_id: int = Field(ge=1, lt=9223372036854775807)


class DeliveryRequest(BaseModel):
    """显式交给管家处理的资料和要求；公开搜索词单独提供。"""

    model_config = ConfigDict(extra="forbid", strict=True)
    request_id: DeliveryId
    sources: list[DeliveryFileSource | DeliveryMessageSource] = Field(min_length=1, max_length=8)
    instructions: str = Field(min_length=1, max_length=2000, pattern=r"\S")
    research_query: str | None = Field(default=None, min_length=1, max_length=300, pattern=r"\S")
    retry_of: DeliveryId | None = None

    @model_validator(mode="after")
    def distinct_sources(self) -> DeliveryRequest:
        """同一条对话或同一版文件不重复占用输入槽。"""
        keys = {
            (source.file_id, source.revision) if isinstance(source, DeliveryFileSource) else source.message_id
            for source in self.sources
        }
        if len(keys) != len(self.sources):
            raise ValueError("整理来源不能重复")
        return self


def delivery_receipt(
    request_id: str, trace_id: str | None, *, state: str,
    error: str | None = None, artifact_id: str | None = None, **extra: Any,
) -> dict[str, Any]:
    """内部终态回执与会话路由状态分离，公开结果不带租约。"""
    return {
        "mode": "butler", "state": "done", "request_id": request_id, "trace_id": trace_id,
        "job_kind": "delivery",
        "delivery": {"state": state, "artifact_id": artifact_id, "error": error, **extra},
    }


def delivery_route_input(request: DeliveryRequest) -> dict[str, Any]:
    """同一类请求使用相同指纹形态，保存时排队也可被管家接手。"""
    return {
        "text": request.instructions, "timezone": "Asia/Shanghai", "input_files": [],
        "delivery_request": request.model_dump(exclude={"request_id"}, exclude_none=True),
    }
