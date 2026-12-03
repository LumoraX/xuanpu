"""资料库的事件类型：导入本模块即登记。载荷只放 id 与状态码，不放文件内容与文件名。"""

from __future__ import annotations

from typing import Literal

from pydantic import BaseModel, ConfigDict

from server.kernel.events.registry import event_type

Change = Literal["renamed", "moved", "deleted", "undeleted", "purged"]


@event_type("vault.FileVersioned")
class FileVersioned(BaseModel):
    """一个文件有了新版本（含首次存入、还原版本）。"""

    model_config = ConfigDict(extra="forbid")

    file_id: str
    version: int
    matter_id: str | None
    by: Literal["owner", "butler", "artisan", "system"]
    # 加法字段：成果的版本带上是哪次活产出的
    job_id: str | None = None


@event_type("vault.FileChanged")
class FileChanged(BaseModel):
    """一个文件的非版本变化：改名、挪事项、删、恢复、彻底删除。"""

    model_config = ConfigDict(extra="forbid")

    file_id: str
    change: Change
