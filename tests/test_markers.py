"""外部服务标记与探测的测试：标记都已注册，探测函数快速返回。"""

from __future__ import annotations

import time

import pytest

from tests.probes import (
    probe_docker,
    probe_local_port,
    probe_network,
    probe_postgres,
    probe_sandbox,
)


def test_markers_registered(pytestconfig: pytest.Config) -> None:
    """所有外部服务标记都在 pyproject 里注册过（避免拼错的标记悄悄失效）。"""
    registered = {m.split(":")[0] for m in pytestconfig.getini("markers")}
    assert {"postgres", "docker", "local_port", "network", "sandbox", "external_repo", "finance"} <= registered


def test_local_port_probe_is_fast() -> None:
    """本机端口探测不得挂住：沙盒禁止监听时要在两秒内返回原因。"""
    started = time.monotonic()
    result = probe_local_port()
    assert time.monotonic() - started < 2.0
    assert result is None or isinstance(result, str)


@pytest.mark.parametrize("probe", [probe_postgres, probe_docker, probe_network, probe_sandbox])
def test_probes_return_reason_or_none(probe: object) -> None:
    """其余探测也在限定时间内返回 None（可用）或跳过原因。"""
    started = time.monotonic()
    result = probe()  # type: ignore[operator]
    assert time.monotonic() - started < 10.0
    assert result is None or (isinstance(result, str) and result)
