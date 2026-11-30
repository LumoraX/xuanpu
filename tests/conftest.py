"""全局测试配置：按标记探测外部服务，探测不到就跳过并说明原因。

标记含义见 ``docs/guides/testing.md``。探测在收集阶段各只做一次（结果缓存），
所以没有外部服务的机器上不会挂住，也不会在每个用例里重复探测。
"""

from __future__ import annotations

from functools import cache
from typing import TYPE_CHECKING

import pytest

from tests.probes import (
    probe_docker,
    probe_local_port,
    probe_network,
    probe_postgres,
    probe_sandbox,
)

if TYPE_CHECKING:
    from collections.abc import Callable

# 标记 -> 探测函数；finance 与 external_repo 不在此列：它们由各自的夹具与命令行选项决定
_PROBES: dict[str, Callable[[], str | None]] = {
    "postgres": probe_postgres,
    "docker": probe_docker,
    "local_port": probe_local_port,
    "network": probe_network,
    "sandbox": probe_sandbox,
}


@cache
def _reason(marker: str) -> str | None:
    """某个标记对应的服务是否可用；缓存，整个会话只探一次。"""
    return _PROBES[marker]()


def pytest_collection_modifyitems(config: pytest.Config, items: list[pytest.Item]) -> None:
    """给带外部服务标记的用例加跳过标记，原因写明缺哪个服务。"""
    for item in items:
        for marker, _probe in _PROBES.items():
            if item.get_closest_marker(marker) is None:
                continue
            reason = _reason(marker)
            if reason is not None:
                item.add_marker(pytest.mark.skip(reason=f"[{marker}] {reason}"))
