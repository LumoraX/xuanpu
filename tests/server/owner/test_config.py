"""``v1.owner`` 配置段的默认值与校验。"""

from __future__ import annotations

import pytest
from pydantic import ValidationError

from server.kernel.config_sections import V1Config
from server.kernel.config_sections.owner import OwnerSection


def test_owner_section_defaults_and_validation() -> None:
    """默认值逐项正确；半截的 OAuth 应用、拼错的键都报错。"""
    s = OwnerSection()
    assert s.signup == "invite"
    assert s.session_ttl_days == 30
    assert s.accept_legacy_session is False
    assert s.legacy_backfill == "off"
    assert s.export_retention_days == 7
    assert s.worker_interval_seconds == 30.0
    assert s.google.client_id is None and s.google.client_secret is None
    assert s.feishu.open_base == "https://open.feishu.cn"
    assert s.feishu.accounts_base == "https://accounts.feishu.cn"
    with pytest.raises(ValidationError):
        OwnerSection.model_validate({"google": {"client_id": "x"}})
    with pytest.raises(ValidationError):
        OwnerSection.model_validate({"feishu": {"app_secret": "x"}})
    with pytest.raises(ValidationError):
        OwnerSection.model_validate({"sigup": "open"})
    with pytest.raises(ValidationError):
        OwnerSection.model_validate({"session_ttl_days": 0})
    assert V1Config.model_validate({"owner": {"signup": "open"}}).owner.signup == "open"
