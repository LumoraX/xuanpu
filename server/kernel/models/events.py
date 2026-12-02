"""模型与用量的事件模型（规范第 5 节）：导入本模块即登记。

事件 payload 只放引用与数字，金额是字符串（JSON 不丢精度）；密钥明文永不进事件。
"""

from __future__ import annotations

from typing import Literal

from pydantic import BaseModel, ConfigDict, Field

from server.kernel.events.registry import event_type


@event_type("usage.ModelCalled")
class ModelCalled(BaseModel):
    """一次模型调用结束（成功、失败或取消）。"""

    model_config = ConfigDict(extra="forbid")

    purpose: str
    tier: str
    provider: str
    model: str
    input_tokens: int
    output_tokens: int
    search_calls: int
    cost_estimate: str | None
    priced: bool
    estimated: bool
    outcome: Literal["ok", "failed", "cancelled"]
    commission_id: str | None


@event_type("usage.SearchRecorded")
class SearchRecorded(BaseModel):
    """独立搜索服务的一笔用量。"""

    model_config = ConfigDict(extra="forbid")

    purpose: str
    provider: str
    calls: int
    cost_estimate: str | None
    commission_id: str | None


@event_type("usage.CapSet")
class CapSet(BaseModel):
    """设、改或去掉月上限；三个字段都为 None 表示去掉。"""

    model_config = ConfigDict(extra="forbid")

    amount: str | None
    unit: Literal["usd", "tokens"] | None
    near_ratio: str | None


@event_type("usage.CapStateChanged")
class CapStateChanged(BaseModel):
    """本月用量状态变了（正常、快到上限、已超上限）；``from`` 是 Python 关键字，故用别名。"""

    model_config = ConfigDict(extra="forbid", populate_by_name=True)

    from_: str = Field(alias="from")
    to: str
    month: str
    spent: str
    cap: str


@event_type("models.ProviderChanged")
class ProviderChanged(BaseModel):
    """主人换了模型服务商或档位对应的模型。"""

    model_config = ConfigDict(extra="forbid")

    provider: str
    models: dict[str, str]


@event_type("models.KeyRemoved")
class KeyRemoved(BaseModel):
    """主人删了模型密钥。"""

    model_config = ConfigDict(extra="forbid")


@event_type("models.KeyRejected")
class KeyRejected(BaseModel):
    """服务商拒绝了这把密钥。"""

    model_config = ConfigDict(extra="forbid")

    provider: str
