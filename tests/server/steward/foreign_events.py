"""测试用：工坊（L9）的事件类型还没登记时，以同名登记最小的载荷模型。

字段照 L9 计划（progress.md 的裁定）：``JobAccepted{job_id, artifact_ids, checks_passed: list[str]}``、
``JobBlocked{job_id, reason_code, needs}``、``JobFailed{job_id, reason_code, alternatives}``。
W0b 的登记要求 ``extra="forbid"``；先用 ``registered()`` 探测，已登记（L9 合进来后）就不重复登记。
只经本目录 ``conftest.py`` 的自动夹具按用例临时登记（``monkeypatch``），用例结束就撤掉，
不污染别的测试目录里同名的替身；生产代码按显式模型读载荷，不依赖这里。
"""

from __future__ import annotations

from typing import TYPE_CHECKING

from pydantic import BaseModel, ConfigDict

from server.kernel.events import registry

if TYPE_CHECKING:
    import pytest


class _JobAccepted(BaseModel):
    """成果交回。"""

    model_config = ConfigDict(extra="forbid")

    job_id: str
    artifact_ids: list[str]
    checks_passed: list[str]


class _JobBlocked(BaseModel):
    """匠人卡住。"""

    model_config = ConfigDict(extra="forbid")

    job_id: str
    reason_code: str
    needs: str


class _JobFailed(BaseModel):
    """匠人失败。"""

    model_config = ConfigDict(extra="forbid")

    job_id: str
    reason_code: str
    alternatives: list[str]


def register_stand_ins(monkeypatch: pytest.MonkeyPatch) -> None:
    """三个工坊事件没登记就临时登记测试用的模型；``monkeypatch`` 在用例结束时撤掉。"""
    for name, model in (("workshop.JobAccepted", _JobAccepted),
                        ("workshop.JobBlocked", _JobBlocked),
                        ("workshop.JobFailed", _JobFailed)):
        try:
            registry.registered(name)
        except registry.UnknownEventType:
            monkeypatch.setitem(registry._REGISTRY, name, model)
