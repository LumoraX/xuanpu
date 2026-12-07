"""进化的事件类型（W4-0 契约稿第 9.2 节）：导入本模块即登记，E1 发出。

``CapabilityProposed`` 上舞台（「提议了一项新本事」，等主人），其余不上。载荷只放引用与 ≤ 200 字
的摘要，不放草稿文件与对话原文；每个模型都 ``extra="forbid"``。
"""

from __future__ import annotations

from pydantic import BaseModel, ConfigDict, Field

from server.contexts.evolution.api import CapabilityKind  # noqa: TC001 —— pydantic 运行时要解析注解
from server.kernel.events.registry import event_type


@event_type("evolution.DraftChecked")
class DraftChecked(BaseModel):
    """一份造匠草稿过完三道门。"""

    model_config = ConfigDict(extra="forbid")

    draft_id: str
    plugin_id: str
    version: str
    all_passed: bool


@event_type("evolution.CapabilityProposed")
class CapabilityProposed(BaseModel):
    """向主人提议了一项新本事（门禁全过才会有）。"""

    model_config = ConfigDict(extra="forbid")

    proposal_id: str
    plugin_id: str
    version: str
    kind: CapabilityKind
    title: str = Field(max_length=120)


@event_type("evolution.CapabilityApproved")
class CapabilityApproved(BaseModel):
    """主人同意启用一项新本事。"""

    model_config = ConfigDict(extra="forbid")

    proposal_id: str
    plugin_id: str
    version: str


@event_type("evolution.CapabilityRejected")
class CapabilityRejected(BaseModel):
    """主人拒绝了一项提议。"""

    model_config = ConfigDict(extra="forbid")

    proposal_id: str
    plugin_id: str
    version: str


@event_type("evolution.CapabilityRolledBack")
class CapabilityRolledBack(BaseModel):
    """一项本事退回了上一版：``version`` 是退回后的版本，``from_version`` 是退掉的版本。"""

    model_config = ConfigDict(extra="forbid")

    proposal_id: str
    plugin_id: str
    version: str
    from_version: str


@event_type("evolution.TrajectoryShared")
class TrajectoryShared(BaseModel):
    """主人确认把一段脱敏对话分享成了评测轨迹。"""

    model_config = ConfigDict(extra="forbid")

    preview_id: str
    trajectory_id: str
    turns: int = Field(ge=1)
    redacted_entities: int = Field(ge=0)


__all__ = [
    "CapabilityApproved", "CapabilityProposed", "CapabilityRejected", "CapabilityRolledBack",
    "DraftChecked", "TrajectoryShared",
]
