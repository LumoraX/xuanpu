"""用 ``OutboundExtension`` 跑管家扩展点的契约（N1 稿第 6.1 节验收 #1 后半：九例全绿）。

扩展的认人目录是假的（有「老张」）；契约台的总线上没有对外命令，``sample_call`` 认出人后建稿得到
「没办成（错误码）」，仍是一段非空文字。登记那一步就是对外的组合模块：段关着什么都不登记。
"""

from __future__ import annotations

from typing import TYPE_CHECKING, Any, ClassVar

from server.composition import outbound as outbound_module
from server.contexts.outbound.application.ports import OutboundPorts
from server.contexts.outbound.application.views import OutboundReader
from server.contexts.steward.outbound.extension import OutboundExtension
from server.kernel.config_sections.v2_outbound import OutboundSection
from tests.contracts.steward_extension_suite import StewardExtensionContract
from tests.fakes.outbound import FakeOutboundDirectory
from tests.fakes.owner import FakeOwnerProfiles
from tests.server.steward.outbound.rig import CONTACTS

if TYPE_CHECKING:
    from server.composition import Composer
    from server.contexts.steward.extensions import StewardExtension


def _unused() -> Any:
    """契约台里用不到的端口。"""
    raise AssertionError("契约台里不该用到")


class TestOutboundExtension(StewardExtensionContract):
    """``OutboundExtension`` 过契约。"""

    segment: ClassVar[str] = "outbound"

    def make_extension(self) -> StewardExtension:
        """假目录（有老张）上的对外扩展；对外接口在契约台里用不到。"""
        directory = FakeOutboundDirectory(CONTACTS)
        ports = OutboundPorts(storage=_unused, gate=_unused, undo=_unused,
                              directory=lambda: directory, outward=_unused, profiles=_unused,
                              issuer=_unused, clock=_unused, settings=OutboundSection())
        return OutboundExtension(api=lambda: OutboundReader(ports), directory=lambda: directory,
                                 profiles=FakeOwnerProfiles)

    def register(self, composer: Composer) -> None:
        """对外的组合模块（段生效才登记）。"""
        outbound_module.compose(composer)

    def sample_call(self) -> tuple[str, dict[str, Any]]:
        """给老张发一条消息，到时没回不发。"""
        return "outbound_send", {"channel": "message", "to": ["老张"],
                                 "body": "老张，我晚十分钟到。", "if_no_reply": "skip"}
