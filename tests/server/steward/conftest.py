"""管家测试的公共夹具：工坊事件（L9 还没并进来）的替身按用例临时登记。"""

from __future__ import annotations

import pytest

from tests.server.steward.foreign_events import register_stand_ins


@pytest.fixture(autouse=True)
def _workshop_event_stand_ins(monkeypatch: pytest.MonkeyPatch) -> None:
    """每个用例前临时登记工坊事件的替身，结束后撤掉。"""
    register_stand_ins(monkeypatch)
