"""通知事件：五个载荷模型都登记、禁多余字段，形状与概览投影的镜像一致。"""

from __future__ import annotations

import pytest
from pydantic import ValidationError

from server.kernel.events.registry import registered
from server.kernel.notify import events
from server.kernel.scope import Compartment, Label

_NAMES = (
    "notify.NotificationPosted",
    "notify.NotificationMerged",
    "notify.NotificationRead",
    "notify.DeliveryFinished",
    "notify.SettingsChanged",
)


def test_payload_models_forbid_extra_and_match_projection() -> None:
    """五个都登记、extra=forbid；三条概览用的字段集合与镜像模型逐字一致。"""
    for name in _NAMES:
        assert registered(name).model_config["extra"] == "forbid"
    assert set(registered("notify.NotificationPosted").model_fields) == {
        "notification_id", "kind", "urgency", "title", "ref", "proactive", "outcome", "at"}
    assert set(registered("notify.NotificationMerged").model_fields) == {
        "notification_id", "merged_count", "at"}
    assert set(registered("notify.NotificationRead").model_fields) == {"notification_ids"}
    assert set(registered("notify.DeliveryFinished").model_fields) == {
        "notification_id", "channel", "outcome", "error_code"}
    assert set(registered("notify.SettingsChanged").model_fields) == {
        "brief_time", "quiet_start", "quiet_end", "daily_limit"}


def test_registered_models_are_ours() -> None:
    """登记的就是本模块的模型。"""
    assert registered("notify.NotificationPosted") is events.NotificationPosted
    assert registered("notify.SettingsChanged") is events.SettingsChanged


def test_delivery_finished_rejects_unknown_outcome() -> None:
    """投递结果只认 done / failed / unknown，渠道只认 email / self_message。"""
    with pytest.raises(ValidationError):
        events.DeliveryFinished.model_validate({
            "notification_id": "ntf_1", "channel": "email", "outcome": "maybe",
            "error_code": None})
    with pytest.raises(ValidationError):
        events.DeliveryFinished.model_validate({
            "notification_id": "ntf_1", "channel": "sms", "outcome": "done",
            "error_code": None})


def test_notify_label_is_private_inferred() -> None:
    """通知与投递的标签：私人隔间、管家推断。"""
    assert Label(Compartment.private(), "inferred") == events.NOTIFY_LABEL
