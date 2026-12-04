"""成果种类表与匠人交付清单（DeliveryManifest）。

沿用旧 ``OutputManifest`` 的严格 JSON 与路径规则，但它的角色写死为旧的会议纪要与
表格摘要两类，不合用，故另立本模型。
"""

from __future__ import annotations

from typing import Literal

from pydantic import BaseModel, ConfigDict, Field, model_validator

KIND_CONTENT_TYPES: dict[str, str] = {
    "docx": "application/vnd.openxmlformats-officedocument.wordprocessingml.document",
    "md": "text/markdown",
    "xlsx": "application/vnd.openxmlformats-officedocument.spreadsheetml.sheet",
    "png": "image/png",
    "html": "text/html",
    "json": "application/json",
}
"""成果种类到内容类型。"""

Kind = Literal["docx", "md", "xlsx", "png", "html", "json"]
"""成果种类；``json`` 只对名片 ``produces`` 含它的匠人生效（第 3 波 N7，验收里查）。"""


class ManifestEntry(BaseModel):
    """清单里的一个文件。"""

    model_config = ConfigDict(extra="forbid", frozen=True)

    path: str = Field(pattern=r"^outputs/[A-Za-z0-9_.\-/]{1,160}$")
    name: str = Field(min_length=1, max_length=255, pattern=r"\S")
    kind: Kind


class DeliveryManifest(BaseModel):
    """匠人交付的文件清单：1 到 8 项，路径唯一且无穿越。"""

    model_config = ConfigDict(extra="forbid", frozen=True)

    artifacts: tuple[ManifestEntry, ...] = Field(min_length=1, max_length=8)

    @model_validator(mode="after")
    def _paths_safe(self) -> DeliveryManifest:
        """路径唯一；路径段里没有 ``.``、``..`` 与空段。"""
        paths = [e.path for e in self.artifacts]
        if len(set(paths)) != len(paths):
            raise ValueError("清单路径重复")
        for path in paths:
            if any(seg in {"", ".", ".."} for seg in path.split("/")):
                raise ValueError("清单路径不安全")
        return self
