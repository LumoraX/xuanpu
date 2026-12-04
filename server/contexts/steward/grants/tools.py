"""``grants_propose`` 工具的入参模型（设计稿第 5.5 节）：``extra="forbid"``，条件只有三种。"""

from __future__ import annotations

from datetime import date  # noqa: TC003 —— pydantic 运行时要解析注解
from typing import Literal

from pydantic import BaseModel, ConfigDict, Field, model_validator

_FORBID = ConfigDict(extra="forbid")


class ConditionArg(BaseModel):
    """一条条件：不冲突、工作时间（start、end、weekdays）、每周至多几次（n）。"""

    model_config = _FORBID

    kind: Literal["no_conflict", "working_hours", "max_per_week"]
    params: dict[str, str] = Field(default_factory=dict)

    @model_validator(mode="after")
    def _params_complete(self) -> ConditionArg:
        """参数要写全：工作时间要 start、end、weekdays，次数要 1–50 的 n；不替主人补默认值。"""
        p = self.params
        if self.kind == "working_hours" and set(p) != {"start", "end", "weekdays"}:
            raise ValueError("working_hours 要写 start、end、weekdays（主人没说就问）")
        if self.kind == "max_per_week" and (set(p) != {"n"} or not p["n"].isdigit()
                                            or not 1 <= int(p["n"]) <= 50):
            raise ValueError("max_per_week 要写 1–50 的 n")
        if self.kind == "no_conflict" and p:
            raise ValueError("no_conflict 不带参数")
        return self


class ScheduleArg(BaseModel):
    """定期办：每周（day 1–7）、每月（day 1–28）、一次（on）。"""

    model_config = _FORBID

    kind: Literal["weekly", "monthly", "once"]
    at: str = Field(pattern=r"^\d{2}:\d{2}$")
    day: int = Field(0, ge=0, le=28)
    brief: str = Field(min_length=1, max_length=200)
    on: date | None = None


class ProposeArgs(BaseModel):
    """「以后这类事别问我」的结构化复述；由代码决定按偏好还是按授权办。"""

    model_config = _FORBID

    actions: list[str] = Field(min_length=1, max_length=6, description="命令名，如 outbound.respond_invite")
    people: list[str] = Field(default_factory=list, max_length=20,
                              description="主人原话里的称呼，逐字")
    relation: str | None = Field(None, description="关系谓词（rel. 开头），如 rel.colleague")
    conditions: list[ConditionArg] = Field(default_factory=list, max_length=3)
    unjudgeable: list[str] = Field(default_factory=list, max_length=5,
                                   description="主人说了、但不属于三种条件的限定，逐字（如「重要的」）")
    until: date | None = Field(None, description="主人说的到期日；没说留空（默认 90 天）")
    schedule: ScheduleArg | None = None


__all__ = ["ConditionArg", "ProposeArgs", "ScheduleArg"]
