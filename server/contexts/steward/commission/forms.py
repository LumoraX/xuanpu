"""委托的表单与入参模型：「更多」的「事务」栏里手动收掉、重新打开一件委托。"""

from __future__ import annotations

from pydantic import BaseModel, ConfigDict, Field

DEFAULT_OUTCOME = "主人说这事不用办了"
"""手动收掉时没写结局，就记这一句。"""


class CloseCommissionInput(BaseModel):
    """收掉一件委托的入参。"""

    model_config = ConfigDict(extra="forbid")

    commission_id: str = Field(json_schema_extra={
        "label": {"zh": "委托", "en": "Commission"}, "ref": "steward.commission"})
    outcome: str = Field(default=DEFAULT_OUTCOME, json_schema_extra={
        "label": {"zh": "结局", "en": "Outcome"}})


class ReopenCommissionInput(BaseModel):
    """重新打开一件委托的入参。"""

    model_config = ConfigDict(extra="forbid")

    commission_id: str = Field(json_schema_extra={
        "label": {"zh": "委托", "en": "Commission"}, "ref": "steward.commission"})


class OpenCommissionsParams(BaseModel):
    """「还没收口的委托」查询没有参数。"""

    model_config = ConfigDict(extra="forbid")
