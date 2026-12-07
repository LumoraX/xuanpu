"""治理的事件类型：导入本模块即登记。载荷只收引用与一句话摘要，不收外部原文。

第 3 波加法（W3-0 契约稿第 10.1、10.2 节）：``GateDecided``、``DecisionRequested``、
``DecisionMade`` 的可选键，以及长期授权、久不回、收回的 12 个新事件。已有事件的新键用
``model_serializer`` 控制落库：``GateDecided``、``DecisionRequested`` 只在有值时写，
``DecisionMade`` 只在发出方写明时写（第二版才写）——第一版的载荷因此逐字不变（开工前收口 C31）。

第 4 波加法（W4-0 契约稿第 9.2 节）：隔间的 ``CompartmentOpened``、``CompartmentExited`` 与
``CrossCompartmentRequested``。
"""

from __future__ import annotations

from datetime import datetime  # noqa: TC003 —— pydantic 运行时要解析注解
from typing import Any, Literal

from pydantic import (
    BaseModel,
    ConfigDict,
    Field,
    SerializerFunctionWrapHandler,  # noqa: TC002 —— pydantic 运行时要解析注解
    model_serializer,
)

from server.contexts.governance.api import GrantEffect  # noqa: TC001 —— 同上
from server.kernel.events.registry import event_type
from server.kernel.gate.ports import Basis, SilenceIntent  # noqa: TC001 —— 同上


def _drop_empty(data: dict[str, Any], keys: frozenset[str]) -> dict[str, Any]:
    """去掉 ``keys`` 里取值为 ``None`` 的键（新可选键只在有值时落库）。"""
    return {k: v for k, v in data.items() if k not in keys or v is not None}


_GATE_DECIDED_V2_KEYS = frozenset({
    "basis", "grant_id", "wait_until", "on_silence", "claimed_origin", "draft_ref",
    "answers", "deadline",
})
"""``GateDecided`` 第二版加的键。"""

_DECISION_REQUESTED_V2_KEYS = frozenset({"wait_until", "draft_ref", "action"})
"""``DecisionRequested`` 第二版加的键。"""

_DECISION_MADE_V2_KEYS = frozenset({"deferral_ref", "action"})
"""``DecisionMade`` 第二版加的键。"""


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
    # 第二版加法（契约稿第 10.1 节）：只在有值时写进载荷
    basis: Basis | None = None
    grant_id: str | None = None
    wait_until: datetime | None = None
    on_silence: SilenceIntent | None = None
    claimed_origin: str | None = None
    draft_ref: str | None = None
    answers: str | None = None
    deadline: datetime | None = None

    @model_serializer(mode="wrap")
    def _omit_empty_v2(self, handler: SerializerFunctionWrapHandler) -> dict[str, Any]:
        """第二版的键为空时不落库，第一版载荷逐字不变。"""
        return _drop_empty(handler(self), _GATE_DECIDED_V2_KEYS)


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
    # 第二版加法（契约稿第 10.1 节）：只在有值时写进载荷
    wait_until: datetime | None = None
    draft_ref: str | None = None
    action: str | None = None

    @model_serializer(mode="wrap")
    def _omit_empty_v2(self, handler: SerializerFunctionWrapHandler) -> dict[str, Any]:
        """第二版的键为空时不落库，第一版载荷逐字不变。"""
        return _drop_empty(handler(self), _DECISION_REQUESTED_V2_KEYS)


@event_type("governance.DecisionMade")
class DecisionMade(BaseModel):
    """主人拍了板。"""

    model_config = ConfigDict(extra="forbid")

    decision_id: str
    resolution: Literal["approved", "rejected"]
    # 第二版加法（契约稿第 10.1 节）：只在 table="v2" 时由发出方写明（可以写空）
    deferral_ref: str | None = None
    action: str | None = None

    @model_serializer(mode="wrap")
    def _omit_unset_v2(self, handler: SerializerFunctionWrapHandler) -> dict[str, Any]:
        """发出方没写明的第二版键不落库；写明了（含空）照写。"""
        data = handler(self)
        return {k: v for k, v in data.items()
                if k not in _DECISION_MADE_V2_KEYS or k in self.model_fields_set}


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


# ---- 第 3 波新事件（契约稿第 10.2 节）：载荷逐字照契约，可空的键也必填 ----


@event_type("governance.GrantProposed")
class GrantProposed(BaseModel):
    """管家复述了一条长期授权，等主人确认（发出者 N2）。"""

    model_config = ConfigDict(extra="forbid")

    grant_id: str
    summary: str
    effect: GrantEffect
    actions: list[str]
    until: datetime
    source_message_id: str | None


@event_type("governance.GrantConfirmed")
class GrantConfirmed(BaseModel):
    """主人确认了一条长期授权。"""

    model_config = ConfigDict(extra="forbid")

    grant_id: str
    until: datetime


@event_type("governance.GrantExtended")
class GrantExtended(BaseModel):
    """主人给长期授权延了期。"""

    model_config = ConfigDict(extra="forbid")

    grant_id: str
    until: datetime


@event_type("governance.GrantRevoked")
class GrantRevoked(BaseModel):
    """主人收回了一条长期授权。"""

    model_config = ConfigDict(extra="forbid")

    grant_id: str


@event_type("governance.GrantExpired")
class GrantExpired(BaseModel):
    """长期授权到期（执行者 system）。"""

    model_config = ConfigDict(extra="forbid")

    grant_id: str


@event_type("governance.GrantScheduleDue")
class GrantScheduleDue(BaseModel):
    """带时间表的长期授权到点；``run_key`` 是 ``grant:<grant_id>:<主人本地日期>``。"""

    model_config = ConfigDict(extra="forbid")

    grant_id: str
    run_key: str


@event_type("governance.GrantUsed")
class GrantUsed(BaseModel):
    """闸门按长期授权放行了一件事（R11，与判定同一事务）。"""

    model_config = ConfigDict(extra="forbid")

    grant_id: str
    decision_id: str
    action: str
    counterparty_ids: list[str]


@event_type("governance.SilenceScheduled")
class SilenceScheduled(BaseModel):
    """一件等主人定的事排上了久不回的时间（发出者 N3）。"""

    model_config = ConfigDict(extra="forbid")

    decision_id: str
    wait_until: datetime
    remind_at: datetime | None
    on_silence: SilenceIntent


@event_type("governance.SilenceReminded")
class SilenceReminded(BaseModel):
    """提醒主人还没回。"""

    model_config = ConfigDict(extra="forbid")

    decision_id: str
    wait_until: datetime
    notification_id: str | None


@event_type("governance.SilenceSettled")
class SilenceSettled(BaseModel):
    """主人久不回，按说好的办（``act``）或先不办；由 ``Gate.settle`` 发出。"""

    model_config = ConfigDict(extra="forbid")

    decision_id: str
    act: bool
    reason: str
    deferral_ref: str | None


@event_type("governance.SilenceSettingsChanged")
class SilenceSettingsChanged(BaseModel):
    """主人改了久不回的设置（开关与等几小时）。"""

    model_config = ConfigDict(extra="forbid")

    enabled: bool
    hours: int


@event_type("governance.DecisionWithdrawn")
class DecisionWithdrawn(BaseModel):
    """管家收回了一件等主人定的事；由 ``Gate.withdraw`` 发出。"""

    model_config = ConfigDict(extra="forbid")

    decision_id: str
    reason: str
    deferral_ref: str | None


# 第三版加法（W4-0 契约稿第 9.2 节）：隔间的开、退与跨隔间请求。隔间写作 ``private`` 或
# ``realm:<realm_id>``（与请求头 ``X-Xuanpu-Compartment`` 同一写法）。


@event_type("governance.CompartmentOpened")
class CompartmentOpened(BaseModel):
    """个人主人名下开了一个组织隔间（发出者 O3）。"""

    model_config = ConfigDict(extra="forbid")

    realm_id: str
    display_name: str = Field(max_length=200)


@event_type("governance.CompartmentExited")
class CompartmentExited(BaseModel):
    """个人主人退出了一个组织隔间（发出者 O3）。"""

    model_config = ConfigDict(extra="forbid")

    realm_id: str
    display_name: str = Field(max_length=200)


@event_type("governance.CrossCompartmentRequested")
class CrossCompartmentRequested(BaseModel):
    """一件事要把别的隔间的内容带过去，停在门前等主人当次确认（发出者 W4-0 的第三版闸门）。"""

    model_config = ConfigDict(extra="forbid")

    decision_id: str
    from_compartments: list[str]
    to_compartment: str
