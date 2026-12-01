"""体验 v1 测试的共用夹具。"""

from __future__ import annotations

from datetime import datetime  # noqa: TC003  pydantic 要在运行时解析

import pytest
from pydantic import BaseModel, ConfigDict

import server.kernel.events.registry as registry


class _Posted(BaseModel):
    """``notify.NotificationPosted`` 的镜像模型（照 L11 设计稿第 4 节）。"""

    model_config = ConfigDict(extra="forbid")
    notification_id: str
    kind: str
    urgency: str
    title: str
    ref: str | None
    proactive: bool
    outcome: str
    at: datetime


class _Merged(BaseModel):
    """``notify.NotificationMerged`` 的镜像模型。"""

    model_config = ConfigDict(extra="forbid")
    notification_id: str
    merged_count: int
    at: datetime


class _Read(BaseModel):
    """``notify.NotificationRead`` 的镜像模型。"""

    model_config = ConfigDict(extra="forbid")
    notification_ids: list[str]


@pytest.fixture
def notify_events(monkeypatch: pytest.MonkeyPatch) -> None:
    """``notify.*`` 已登记就用现成的；没登记时临时登记镜像模型，用例结束自动撤掉。"""
    mirrors: dict[str, type[BaseModel]] = {
        "notify.NotificationPosted": _Posted,
        "notify.NotificationMerged": _Merged,
        "notify.NotificationRead": _Read,
    }
    for name, model in mirrors.items():
        try:
            registry.registered(name)
        except registry.UnknownEventType:
            monkeypatch.setitem(registry._REGISTRY, name, model)
