"""第三版新端口的一整套假实现（W4-0 契约稿第 11 节）。

供 ``tests.fakes.composition`` 在第三版生效时接上。

只在 ``fake_ports(v3=True)``（组合根 ``composer.v3_active()`` 为真）时出现；第三版关着时这些端口一个
都不接，组合结果与合并前逐字相同。各线的真组合模块接上自己的实现后，``composition_filler`` 只补
还没人实现的那几个。

几点约定：

- 互联：一张 ``FakeFederationNetwork`` 当四个端口；主人要先 ``add_owner`` 登记
  （取 ``composer.port(FederationIdentity)`` 转成假网络再调）；
- 组织：``FakeOrganizationApi`` 与第一版的 ``OwnerProfiles`` 共用同一份假资料，建成的组织在资料里就是
  ``kind="organization"``；
- 隔间：``FakeCompartmentsApi`` 不带清理钩子（钩子经 ``composer.extend`` 登记，真实现 O3 去收）；
- 插件：官方根公钥表为空，任何包都不算官方（与 ``v3.market.official_public_keys`` 的缺省一致）；
- 进化：L3 缺省全过；浏览器沙盒 ``BrowserSandboxPort`` 没有假实现，不接。
"""

from __future__ import annotations

from typing import TYPE_CHECKING, Any

from server.contexts.evolution.api import EvolutionApi
from server.contexts.governance.compartments_api import CompartmentsApi
from server.contexts.organization.api import OrganizationApi
from server.kernel.federation.ports import (
    FederationIdentity,
    FederationInbox,
    FederationOutbox,
    MembershipRegistry,
)
from server.kernel.plugins.ports import MarketCatalogPort, OwnerPluginHost, SandboxTestRunner
from server.kernel.scope import CompartmentAccess, OrgAdminVerifier
from tests.fakes.compartments import FakeCompartmentsApi
from tests.fakes.evolution import FakeEvolutionApi
from tests.fakes.federation import FakeFederationNetwork
from tests.fakes.organization import FakeOrganizationApi
from tests.fakes.plugins import FakeMarketCatalog, FakeOwnerPluginHost, FakeSandboxTestRunner
from tests.fakes.scope import FakeCompartmentAccess, FakeOrgAdminVerifier

if TYPE_CHECKING:
    from collections.abc import Callable
    from datetime import datetime

    from tests.fakes.owner import FakeOwnerProfiles


def v3_ports(profiles: FakeOwnerProfiles,
             now: Callable[[], datetime]) -> dict[type[Any], object]:
    """第三版的新端口，以端口类型为键；``profiles`` 与第一版共用，``now`` 是假时钟。"""
    network = FakeFederationNetwork(now)
    return {
        OrgAdminVerifier: FakeOrgAdminVerifier(),
        CompartmentAccess: FakeCompartmentAccess(),
        FederationIdentity: network,
        FederationOutbox: network,
        FederationInbox: network,
        MembershipRegistry: network,
        OrganizationApi: FakeOrganizationApi(profiles=profiles),
        CompartmentsApi: FakeCompartmentsApi(now),
        MarketCatalogPort: FakeMarketCatalog(official_keys=()),
        OwnerPluginHost: FakeOwnerPluginHost(now, official_keys=()),
        SandboxTestRunner: FakeSandboxTestRunner(),
        EvolutionApi: FakeEvolutionApi(now),
    }


__all__ = ["v3_ports"]
