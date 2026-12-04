"""用测试扩展 ``ProbeExtension`` 跑一遍管家扩展点的契约（W3-0b 计划 Task 14）。

``ProbeExtension`` 没有自己的配置段：登记那一步借 ``research`` 段名，段关着就不登记。
"""

from __future__ import annotations

from typing import TYPE_CHECKING, Any, ClassVar

from server.contexts.steward.extensions import StewardExtension
from tests.contracts.steward_extension_suite import StewardExtensionContract
from tests.fakes.steward_extension import ProbeExtension

if TYPE_CHECKING:
    from server.composition import Composer


def register_probe(composer: Composer) -> None:
    """测试扩展的「组合模块」：借用的段生效才登记。"""
    if composer.v2_active("research"):
        composer.extend(StewardExtension, ProbeExtension())  # type: ignore[type-abstract]


class TestProbeExtension(StewardExtensionContract):
    """``ProbeExtension`` 过契约。"""

    segment: ClassVar[str] = "research"
    expects_candidate: ClassVar[bool] = True

    def make_extension(self) -> StewardExtension:
        """新的测试扩展。"""
        return ProbeExtension()

    def register(self, composer: Composer) -> None:
        """借 ``research`` 段登记。"""
        register_probe(composer)

    def sample_call(self) -> tuple[str, dict[str, Any]]:
        """回声一句，顺带加一条候选。"""
        return "probe_echo", {"text": "你好", "candidate": "主人最近常提茶"}
