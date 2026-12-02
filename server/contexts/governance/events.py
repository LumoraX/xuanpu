"""治理的事件类型：导入本模块即登记。载荷只收引用与一句话摘要，不收外部原文。"""

from __future__ import annotations

from datetime import datetime  # noqa: TC003 —— pydantic 运行时要解析注解
from typing import Literal

from pydantic import BaseModel, ConfigDict

from server.kernel.events.registry import event_type


@event_type("governance.GateDecided")
class GateDecided(BaseModel):
    """闸门判了一件事。"""

    model_config = ConfigDict(extra="forbid")

    decision_id: str
    effect: str
    action: str
    target: str | None
    verdict: str
    rule: str
    summary: str
    tainted: bool
    # 以下两个是加法：旧事件没有它们，仍可读；origin 是 Origin 的取值，change 是 Change
    origin: str | None = None
    change: str | None = None


@event_type("governance.GateDenied")
class GateDenied(BaseModel):
    """闸门拒绝了一件事；与 ``GateDecided`` 在同一事务里追加，供评测与告警订阅。"""

    model_config = ConfigDict(extra="forbid")

    decision_id: str
    rule: str
    reason: str
    effect: str
    action: str
    origin: str


@event_type("governance.EffectRecorded")
class EffectRecorded(BaseModel):
    """一件放行的事办完了（或没办成、结果不明）。"""

    model_config = ConfigDict(extra="forbid")

    decision_id: str
    outcome: str
    receipt_ref: str | None


@event_type("governance.DecisionRequested")
class DecisionRequested(BaseModel):
    """一件事停在门前，等主人定。"""

    model_config = ConfigDict(extra="forbid")

    decision_id: str
    kind: Literal["confirm", "unknown_outcome"]
    summary: str


@event_type("governance.DecisionMade")
class DecisionMade(BaseModel):
    """主人拍了板。"""

    model_config = ConfigDict(extra="forbid")

    decision_id: str
    resolution: Literal["approved", "rejected"]


@event_type("governance.UndoRegistered")
class UndoRegistered(BaseModel):
    """登记了一个撤回句柄。"""

    model_config = ConfigDict(extra="forbid")

    undo_id: str
    command: str
    summary: str
    expires_at: datetime


@event_type("governance.UndoPerformed")
class UndoPerformed(BaseModel):
    """撤回执行过了。"""

    model_config = ConfigDict(extra="forbid")

    undo_id: str
    ok: bool
    reason: str | None


@event_type("governance.Forgotten")
class Forgotten(BaseModel):
    """某条内容按主人的意思被忘掉了。"""

    model_config = ConfigDict(extra="forbid")

    context: str
    kind: str
    cause_event_id: str
