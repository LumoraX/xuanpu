"""纠偏学习的事件类型（W4-0 契约稿第 9.2 节）：导入本模块即登记，E2 发出。

舞台短句「记住了你的纠正」，不等主人。载荷只放引用与 ≤ 200 字的脱敏摘要，不放对话原文；每个
模型都 ``extra="forbid"``。它算管家上下文的公开入口：进化上下文订阅它来起草新本事。
"""

from __future__ import annotations

from typing import Literal

from pydantic import BaseModel, ConfigDict, Field

from server.kernel.events.registry import event_type

CorrectionKind = Literal["referent", "schedule", "todo", "preference"]
"""纠正的种类（E2 设计稿第 2 节的四类高频纠偏）：改人或称呼 / 改日程 / 改待办或合并重复 /
改习惯偏好。"""

PatternKind = Literal["repeated_commission"]
"""反复出现的事的种类：眼下只有「同一结构的委托反复出现」（E2 按结构指纹统计）。"""


@event_type("steward.CorrectionLearned")
class CorrectionLearned(BaseModel):
    """从主人的一次纠正里记下（或改写）了一条偏好断言。"""

    model_config = ConfigDict(extra="forbid")

    assertion_id: str
    kind: CorrectionKind
    summary: str = Field(max_length=200)


@event_type("steward.PatternSpotted")
class PatternSpotted(BaseModel):
    """发现一类反复出现的事（够 ``v3.learning.repeat_threshold`` 次）。

    ``assertion_id`` 是这类事落成的那条断言；还没落成断言时为空。``occurrences`` 是窗口里
    出现的次数。
    """

    model_config = ConfigDict(extra="forbid")

    pattern_id: str
    assertion_id: str | None = None
    kind: PatternKind
    summary: str = Field(max_length=200)
    occurrences: int = Field(ge=1)


__all__ = ["CorrectionKind", "CorrectionLearned", "PatternKind", "PatternSpotted"]
