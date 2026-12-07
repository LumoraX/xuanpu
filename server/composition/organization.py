"""组合模块 ``organization``：第 4 波 O2（组织上下文与席位）；段关着时什么都不登记。

段开关是 ``v3.organization.enabled``，生效还要第一、二、三版总开关都开着（``Composer.v3_active``）。
生效时：
- 交出 ``OrganizationApi`` 与 ``OrgAdminVerifier``（同一个 ``OrganizationService``）；
- 登记八条领域命令与四条查询；
- 订阅 ``federation.MemberLeft``（离职成员席位标待补人、挂起在途交办）与
  ``federation.EnvelopeReceived``（成员交办回执、交付与审批决定）；
- 登记组织管家扩展 ``OrganizationStewardExtension``（个人主人下零工具、零上下文、零提示词）。
"""

from __future__ import annotations

import logging
from typing import TYPE_CHECKING, cast

from server.composition._clock import clock_of
from server.contexts.organization import events as _events  # noqa: F401 —— 导入即登记事件类型
from server.contexts.organization.api import OrganizationApi
from server.contexts.organization.v3.application.service import OrganizationService
from server.contexts.organization.v3.forms import (
    OrganizationCommands,
    command_specs,
    query_specs,
)
from server.contexts.steward.commission.api import CommissionApi
from server.contexts.steward.extensions import StewardExtension
from server.contexts.steward.organization.extension import OrganizationStewardExtension
from server.contexts.workshop.api import WorkshopApi
from server.kernel.federation.ports import FederationOutbox, MembershipRegistry
from server.kernel.notify.ports import Notifier
from server.kernel.owner.directory import OwnerDirectory
from server.kernel.owner.ports import OwnerProfiles
from server.kernel.scope import OrgAdminVerifier, OwnerId, ScopeIssuer
from server.kernel.storage.controlplane.store import ControlPlaneStore
from server.kernel.storage.ports import Storage

if TYPE_CHECKING:
    from collections.abc import Callable

    from server.composition import Composer
    from server.kernel.config_sections.v3_organization import OrganizationSection

logger = logging.getLogger(__name__)

MEMBER_LEFT_HANDLER = "organization.member_left"
"""订阅 ``federation.MemberLeft`` 的事件处理器名。"""
ENVELOPE_HANDLER = "organization.envelope_received"
"""订阅 ``federation.EnvelopeReceived`` 的事件处理器名。"""


def _optional_port[T](composer: Composer, port_type: type[T]) -> Callable[[], T | None]:
    """延迟取可选端口：没接上时返回 ``None``。"""

    def get() -> T | None:
        """当前组合根里的端口实例或 ``None``。"""
        return cast("T | None", composer.ports().get(port_type))

    return get


def add_extension(
    composer: Composer,
    *,
    org: Callable[[], OrganizationApi],
    profiles: Callable[[], OwnerProfiles],
    is_org_hint: Callable[[OwnerId], bool] | None = None,
) -> None:
    """登记组织管家扩展：仅在 ``v3.organization`` 生效时登记。"""
    if not composer.v3_active("organization"):
        return
    composer.extend(
        StewardExtension,
        OrganizationStewardExtension(
            org=org,
            profiles=profiles,
            clock=clock_of(composer),
            is_org_hint=is_org_hint,
        ),
    )


def compose(composer: Composer) -> None:
    """第 4 波 O2 的组合模块；段关着或端口被覆盖时什么都不登记。"""
    if not composer.v3_active("organization"):
        return
    taken = composer.ports()
    if OrganizationApi in taken or OrgAdminVerifier in taken:
        logger.info("OrganizationApi / OrgAdminVerifier 已被覆盖交出，organization 段不另登记")
        return

    section = cast("OrganizationSection", composer.v3_section("organization"))
    now = clock_of(composer)
    storage = composer.require(Storage).get
    directory = composer.require(OwnerDirectory).get
    profiles = composer.require(OwnerProfiles).get
    issuer = composer.require(ScopeIssuer).get
    membership = composer.require(MembershipRegistry).get

    service = OrganizationService(
        storage=storage,
        directory=directory,
        profiles=profiles,
        issuer=issuer,
        membership=membership,
        outbox=_optional_port(composer, FederationOutbox),
        workshop=_optional_port(composer, WorkshopApi),
        notifier=_optional_port(composer, Notifier),
        commission=_optional_port(composer, CommissionApi),
        control=_optional_port(composer, ControlPlaneStore),
        clock=now,
        max_active_goals=section.max_active_goals,
    )

    composer.provide(OrganizationApi, service)
    composer.provide(OrgAdminVerifier, service)

    commands = OrganizationCommands(lambda: service)
    for spec in command_specs(commands):
        composer.register_command(spec)
    for query in query_specs(lambda: service):
        composer.register_query(query)

    composer.on_event("federation.MemberLeft", service.on_member_left, MEMBER_LEFT_HANDLER)
    composer.on_event("federation.EnvelopeReceived", service.on_envelope_received, ENVELOPE_HANDLER)

    add_extension(
        composer,
        org=lambda: service,
        profiles=profiles,
        is_org_hint=service.is_known_org,
    )


__all__ = ["ENVELOPE_HANDLER", "MEMBER_LEFT_HANDLER", "add_extension", "compose"]
