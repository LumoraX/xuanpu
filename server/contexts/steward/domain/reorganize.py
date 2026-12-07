"""信息重新整理的领域模型：由模型依据语义与主人提示词产出的结构化整理动作与方案。"""

from __future__ import annotations

from typing import Literal

from pydantic import BaseModel, ConfigDict, Field, model_validator

ActionKind = Literal["promote_to_document", "reclassify", "deactivate", "merge"]
EntityKindChoice = Literal["person", "organization", "matter", "document"]


class ReorganizeAction(BaseModel):
    """单条实体/文档整理动作（模型生成、前端预览勾选、后端逐条可撤回执行）。"""

    model_config = ConfigDict(extra="forbid")

    kind: ActionKind
    entity_id: str | None = None
    new_kind: EntityKindChoice | None = None
    new_name: str | None = None
    document_name: str | None = None
    matter_title: str | None = None
    folder: str = ""
    attributes: dict[str, str] = Field(default_factory=dict)
    keep_id: str | None = None
    merge_id: str | None = None
    reason: str = ""

    @model_validator(mode="after")
    def _validate_by_kind(self) -> ReorganizeAction:
        """按动作种类检查必填字段，防止模型产出残缺动作。"""
        if self.kind == "promote_to_document":
            if not (self.entity_id and self.document_name and self.matter_title):
                raise ValueError(
                    "promote_to_document 必须提供 entity_id、document_name 与 matter_title"
                )
        elif self.kind == "reclassify":
            if not (self.entity_id and self.new_kind):
                raise ValueError("reclassify 必须提供 entity_id 与 new_kind")
        elif self.kind == "deactivate":
            if not self.entity_id:
                raise ValueError("deactivate 必须提供 entity_id")
        elif self.kind == "merge":
            if not (self.keep_id and self.merge_id) or self.keep_id == self.merge_id:
                raise ValueError("merge 必须提供不同的 keep_id 与 merge_id")
        return self


class ReorganizePlan(BaseModel):
    """一次信息重新整理的预览方案。"""

    model_config = ConfigDict(extra="forbid")

    summary: str
    actions: list[ReorganizeAction] = Field(default_factory=list)


__all__ = ["ActionKind", "EntityKindChoice", "ReorganizeAction", "ReorganizePlan"]
