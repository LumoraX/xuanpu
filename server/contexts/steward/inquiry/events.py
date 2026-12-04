"""查证的事件类型（契约稿第 10.2 节）：导入本模块即登记；发出者是 N4。

载荷只放引用、计数与取值类字段；``InquiryOpened.question`` 是 ≤ 120 字的问题摘要，不放查到的原文。
"""

from __future__ import annotations

from typing import Literal

from pydantic import BaseModel, ConfigDict, Field

from server.kernel.events.registry import event_type

__all__ = ["InquiryOpened", "InquiryProgressed", "InquiryResolved", "InquiryShelved"]


@event_type("steward.InquiryOpened")
class InquiryOpened(BaseModel):
    """去外面查证（舞台：去外面查证 / Went to check）。

    ``kind``：查一次还是盯着；``urgency``：现在要还是先留线索；``trigger``：主人问的、管家发现
    的缺口、主人填表开的；``max_searches``：这次最多搜几次。
    """

    model_config = ConfigDict(extra="forbid")

    inquiry_id: str
    kind: Literal["once", "watch"]
    urgency: Literal["now", "lead"]
    trigger: Literal["owner_asked", "gap", "owner_form"]
    question: str = Field(max_length=120)
    max_searches: int


@event_type("steward.InquiryProgressed")
class InquiryProgressed(BaseModel):
    """查证有了进展：搜了、读了、派给匠人了；``count`` 是这一步的累计数。"""

    model_config = ConfigDict(extra="forbid")

    inquiry_id: str
    step: Literal["searched", "read", "dispatched"]
    count: int


@event_type("steward.InquiryResolved")
class InquiryResolved(BaseModel):
    """查证完了：几条发现、记进记忆的断言号、几处来源说法一致。"""

    model_config = ConfigDict(extra="forbid")

    inquiry_id: str
    findings: int
    assertion_ids: list[str]
    agreeing_sources: int


@event_type("steward.InquiryShelved")
class InquiryShelved(BaseModel):
    """查证搁下了（不上舞台，记成线索、不出声）；``reason`` 说为什么。"""

    model_config = ConfigDict(extra="forbid")

    inquiry_id: str
    reason: Literal["not_urgent", "budget", "no_outside", "search_unavailable", "cancelled",
                    "nothing_changed"]
