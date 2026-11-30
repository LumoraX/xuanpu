"""连接事件类型的登记与校验测试。"""

from __future__ import annotations

import pytest
from pydantic import ValidationError

from server.contexts.connections import events
from server.kernel.events.registry import registered

NAMES = {
    "connections.ConnectionAdded": events.ConnectionAdded,
    "connections.ConnectionRemoved": events.ConnectionRemoved,
    "connections.ConnectionNeedsReauth": events.ConnectionNeedsReauth,
    "connections.CapabilityToggled": events.CapabilityToggled,
    "connections.PrimaryChanged": events.PrimaryChanged,
    "connections.SearchChanged": events.SearchChanged,
}


def test_all_six_registered() -> None:
    """六个类型都登记到对应的模型。"""
    for name, model in NAMES.items():
        assert registered(name) is model


def test_payloads_valid_and_extra_rejected() -> None:
    """合法载荷通过，多余字段被拒。"""
    events.ConnectionAdded(connection_id="c", provider="google")
    events.ConnectionRemoved(connection_id="c", provider="feishu", revoked=False)
    events.ConnectionNeedsReauth(connection_id="c", provider="google")
    events.CapabilityToggled(connection_id="c", kind="mail", enabled=True)
    events.PrimaryChanged(kind="calendar", connection_id=None, previous="c")
    events.SearchChanged(enabled=True, provider="search-model")
    with pytest.raises(ValidationError):
        events.ConnectionAdded(connection_id="c", provider="google", token="x")  # type: ignore[call-arg]
    with pytest.raises(ValidationError):
        events.PrimaryChanged(kind="mail", connection_id=None, previous=None)  # type: ignore[arg-type]
