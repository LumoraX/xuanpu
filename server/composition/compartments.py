"""组合模块 ``compartments``：第 4 波 O3（隔间、跨隔间与退出）。段关着时什么都不登记。

段开关是 ``v3.compartments.enabled``，生效还要第一、二、三版总开关都开着（``Composer.v3_active``）。
生效时：
- 交出 ``CompartmentsApi`` 与 ``CompartmentAccess``（同一个 ``CompartmentsService``）；
- 经 ``composer.extend(CompartmentCleaner, ...)`` 登记记忆与资料库清理器；
- 登记命令 ``compartments.respond_assignment``、``compartments.exit`` 与查询 ``compartments.list``、
  ``compartments.org_goals``；
- 经 ``composer.extend(StewardExtension, ...)`` 登记成员侧组织协作管家扩展；
- 订阅 ``federation.MemberJoined`` 与 ``federation.EnvelopeReceived`` 分发组织交办、拍板与清缓存请求。
"""

from __future__ import annotations

import logging
from typing import TYPE_CHECKING, cast

from server.composition._clock import clock_of
from server.contexts.governance import events as _gov_events  # noqa: F401 —— 导入即登记事件类型
from server.contexts.governance.compartments.application.cleaners import (
    MemoryCompartmentCleaner,
    VaultCompartmentCleaner,
)
from server.contexts.governance.compartments.application.service import CompartmentsService
from server.contexts.governance.compartments.forms import command_specs, query_specs
from server.contexts.governance.compartments_api import CompartmentCleaner, CompartmentsApi
from server.contexts.organization.api import OrganizationApi
from server.contexts.steward.adapters.documents import StewardDocuments
from server.contexts.steward.commission.api import CommissionApi
from server.contexts.steward.compartments.extension import CompartmentsStewardExtension
from server.contexts.steward.compartments.inbox_handlers import (
    ENVELOPE_HANDLER,
    JOINED_HANDLER,
    CompartmentInboxHandlers,
)
from server.contexts.steward.extensions import StewardExtension
from server.kernel.federation import events as _fed_events  # noqa: F401 —— 导入即登记事件类型
from server.kernel.federation.ports import FederationOutbox, MembershipRegistry
from server.kernel.notify.ports import Notifier
from server.kernel.owner.ports import OwnerProfiles
from server.kernel.scope import CompartmentAccess, ScopeIssuer
from server.kernel.storage.ports import Storage

if TYPE_CHECKING:
    from collections.abc import Callable

    from server.composition import Composer

logger = logging.getLogger(__name__)


def _optional[T](composer: Composer, port: type[T]) -> Callable[[], T | None]:
    """可选端口的延迟取法：没接时交回 ``None``。"""

    def get() -> T | None:
        """当前组合根里这个端口的实现；没接为 ``None``。"""
        found = composer.ports().get(port)
        return None if found is None else cast("T", found)

    return get


def add_extension(
    composer: Composer,
    compartments: Callable[[], CompartmentsApi],
) -> None:
    """管家扩展 ``compartments``：段生效才登记（扩展契约的 ``register`` 钩子也走这里）。"""
    if not composer.v3_active("compartments"):
        return
    composer.extend(
        StewardExtension,
        CompartmentsStewardExtension(compartments=compartments),
    )


def compose(composer: Composer) -> None:
    """第 4 波 O3 的组合模块；段关着或端口被覆盖时什么都不登记。"""
    if not composer.v3_active("compartments"):
        return
    taken = composer.ports()
    if CompartmentsApi in taken or CompartmentAccess in taken:
        logger.info("CompartmentsApi / CompartmentAccess 已被覆盖交出，compartments 段不另登记")
        return

    storage = composer.require(Storage).get
    profiles = composer.require(OwnerProfiles).get
    issuer = composer.require(ScopeIssuer).get
    now = clock_of(composer)

    service = CompartmentsService(
        storage=storage,
        profiles=profiles,
        issuer=issuer,
        clock=now,
        cleaners=lambda: composer.extensions(CompartmentCleaner),
    )
    composer.provide(CompartmentsApi, service)
    composer.provide(CompartmentAccess, service)

    composer.extend(CompartmentCleaner, MemoryCompartmentCleaner(storage))
    composer.extend(CompartmentCleaner, VaultCompartmentCleaner(storage))

    outbox = _optional(composer, FederationOutbox)
    registry = _optional(composer, MembershipRegistry)
    org_api = _optional(composer, OrganizationApi)

    for spec in command_specs(service=lambda: service, outbox=outbox, registry=registry):
        composer.register_command(spec)
    for query in query_specs(service=lambda: service, org_api=org_api, issuer=issuer):
        composer.register_query(query)

    add_extension(composer, lambda: service)

    docs = StewardDocuments(storage, clock=now)
    inbox = CompartmentInboxHandlers(
        compartments=lambda: service,
        registry=registry,
        outbox=outbox,
        storage=storage,
        issuer=issuer,
        commission=composer.require(CommissionApi).get,
        docs=lambda: docs,
        notifier=_optional(composer, Notifier),
        clock=now,
    )
    composer.on_event("federation.MemberJoined", inbox.on_member_joined, JOINED_HANDLER)
    composer.on_event("federation.EnvelopeReceived", inbox.on_envelope_received, ENVELOPE_HANDLER)


__all__ = ["add_extension", "compose"]
