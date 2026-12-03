"""旧工坊代码的两处底线修复：严格名单、保留密钥名。"""

from __future__ import annotations

from types import SimpleNamespace
from typing import Any, cast

import pytest

from server.contexts.workshop.capabilities.preflight import validate_config
from server.contexts.workshop.capabilities.schemas import PreviewInput
from server.contexts.workshop.work_tasks.activity import ActivityConfig
from server.contexts.workshop.work_tasks.config import DurableExecutionConfig
from server.kernel.errors import PermissionDeniedError


@pytest.mark.parametrize("cls", [DurableExecutionConfig, ActivityConfig])
def test_allows_is_strict_allowlist(cls: Any) -> None:
    """空名单谁都不放；名单内才放；关闭恒假。"""
    assert cls(enabled=True, tenant_ids=()).allows("t1") is False
    on = cls(enabled=True, tenant_ids=("t1",))
    assert on.allows("t1") is True
    assert on.allows("t2") is False
    assert cls(enabled=False, tenant_ids=("t1",)).allows("t1") is False


def test_secret_refs_refuse_reserved_names() -> None:
    """密钥引用指向平台保留名时拒绝。"""
    delivery = SimpleNamespace(
        requirements=SimpleNamespace(public_config={}, secret_refs=["slot"]),
        permissions=SimpleNamespace(connections=[]),
    )
    body = PreviewInput(request_id="req1", revision=1,
                        secret_refs={"slot": "im-outreach-hmac"})
    with pytest.raises(PermissionDeniedError):
        validate_config(cast("Any", delivery), body)
