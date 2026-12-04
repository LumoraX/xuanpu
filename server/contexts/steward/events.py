"""管家的事件类型：导入本模块即登记。载荷只收引用与摘要，不收对话原文。"""

from __future__ import annotations

from typing import Literal

from pydantic import BaseModel, ConfigDict

from server.kernel.events.registry import event_type


@event_type("steward.MessageReceived")
class MessageReceived(BaseModel):
    """收到主人一条话。"""

    model_config = ConfigDict(extra="forbid")

    message_id: str
    attachment_count: int


@event_type("steward.AckSent")
class AckSent(BaseModel):
    """给了回执；latency_ms 供验收「3 秒内」。"""

    model_config = ConfigDict(extra="forbid")

    message_id: str
    latency_ms: int


@event_type("steward.ReplySent")
class ReplySent(BaseModel):
    """管家发出一条回复；asks_owner 与 proactive 是 L13 算过度主动率的依据。"""

    model_config = ConfigDict(extra="forbid")

    message_id: str
    reply_to: str | None
    card_kinds: list[str]
    asks_owner: bool
    proactive: bool


@event_type("steward.ItemFiled")
class ItemFiled(BaseModel):
    """把主人说的事归了档。ref_kind 的 commitment、matter 是本线的加法。"""

    model_config = ConfigDict(extra="forbid")

    source_message_id: str
    ref_kind: Literal["file", "assertion", "todo", "event", "commitment", "matter"]
    ref_id: str
    matter_id: str | None


@event_type("steward.ConcernRaised")
class ConcernRaised(BaseModel):
    """管家发现一件值得关注的事；surfaced 表示是否真的告诉了主人。"""

    model_config = ConfigDict(extra="forbid")

    concern_id: str
    kind: Literal["conflict", "stall", "deadline", "prep", "outside_unavailable", "decision",
                  "contradiction", "interest"]
    score: float
    surfaced: bool
    ref: str | None


@event_type("steward.BriefComposed")
class BriefComposed(BaseModel):
    """编了一份禀报（晨报）。"""

    model_config = ConfigDict(extra="forbid")

    brief_id: str
    item_refs: list[str]
    outcome: Literal["delivered", "deferred", "skipped_budget", "empty"]


@event_type("steward.ConcernDismissed")
class ConcernDismissed(BaseModel):
    """主人说这件事不用再提。"""

    model_config = ConfigDict(extra="forbid")

    concern_id: str
    kind: str


@event_type("steward.FollowUpNudged")
class FollowUpNudged(BaseModel):
    """管家对一个跟进项催了一次。"""

    model_config = ConfigDict(extra="forbid")

    followup_id: str
    ref: str | None


@event_type("steward.SoulChanged")
class SoulChanged(BaseModel):
    """魂改了。"""

    model_config = ConfigDict(extra="forbid")

    version: int


@event_type("steward.ProfileChanged")
class ProfileChanged(BaseModel):
    """管家的名字或对外名义改了。"""

    model_config = ConfigDict(extra="forbid")

    version: int
