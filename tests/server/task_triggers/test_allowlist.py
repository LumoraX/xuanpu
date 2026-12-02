"""后台安排的灰度名单是严格名单：空名单谁都不放行（不再表示全部租户）。"""

from __future__ import annotations

from server.contexts.agenda.task_triggers.models import TriggerConfig


def test_empty_list_allows_nobody() -> None:
    """开着但名单为空：谁都不放行。"""
    assert TriggerConfig(enabled=True).allows("acme") is False


def test_listed_tenant_allowed() -> None:
    """只放行名单里的租户；没有租户（None）不放行。"""
    config = TriggerConfig(enabled=True, tenant_ids=("acme",))
    assert config.allows("acme") is True
    assert config.allows("beta") is False
    assert config.allows(None) is False


def test_disabled_allows_nobody() -> None:
    """关着时名单里的也不放行。"""
    assert TriggerConfig(enabled=False, tenant_ids=("acme",)).allows("acme") is False
