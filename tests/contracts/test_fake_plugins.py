"""用假实现跑市场与插件宿主的契约套件（W4-0 契约稿第 7 节），外加插件事件的登记与载荷。"""

from __future__ import annotations

from datetime import UTC, datetime
from typing import TYPE_CHECKING

import pytest
from pydantic import ValidationError

from server.composition import import_event_modules
from server.kernel.errors import NotFoundError, PackageInvalidError
from server.kernel.events.registry import registered
from server.kernel.plugins.ports import PluginSignatureInvalid
from tests.contracts.market_suite import (
    OFFICIAL_PUBLIC,
    MarketAndSigningContract,
    plugin_archive,
    release,
    sign,
)
from tests.contracts.plugin_host_suite import OwnerPluginHostContract, PluginHostHarness
from tests.fakes.plugins import (
    FakeMarketCatalog,
    FakeOwnerPluginHost,
    FakeSandboxTestRunner,
    OfficialRelease,
)
from tests.fakes.scope import scope_for

if TYPE_CHECKING:
    from collections.abc import Callable, Sequence

    from server.kernel.plugins.ports import MarketCatalogPort


class TestFakeMarket(MarketAndSigningContract):
    """``FakeMarketCatalog`` 过市场与签名契约。"""

    def make_market(self, *, official_keys: Sequence[str],
                    releases: Sequence[OfficialRelease]) -> MarketCatalogPort:
        """内存市场，上架给的版本。"""
        return FakeMarketCatalog(official_keys=official_keys, releases=releases)


class TestFakePluginHost(OwnerPluginHostContract):
    """``FakeOwnerPluginHost`` 与 ``FakeSandboxTestRunner`` 过宿主契约。"""

    def make_host(self, clock: Callable[[], datetime], *,
                  official_keys: Sequence[str]) -> PluginHostHarness:
        """假宿主与静态数测试的沙盒。"""
        host = FakeOwnerPluginHost(clock, official_keys=official_keys)
        return PluginHostHarness(host=host, sandbox=FakeSandboxTestRunner(),
                                 put_data=host.put_data, read_data=host.read_data)


def test_market_refuses_to_list_unofficial_release() -> None:
    """假市场只上架官方根公钥签的版本。"""
    good = release()
    third = OfficialRelease(archive=good.archive,
                            signature=sign(good.archive, plugin_archive()[1],
                                           key=bytes(range(32, 64))),
                            display_name={}, summary={})
    with pytest.raises(PluginSignatureInvalid):
        FakeMarketCatalog(official_keys=[OFFICIAL_PUBLIC], releases=[third])
    with pytest.raises(PluginSignatureInvalid):
        FakeMarketCatalog(official_keys=[], releases=[good])
    with pytest.raises(PackageInvalidError):
        FakeMarketCatalog(official_keys=[OFFICIAL_PUBLIC]).publish(
            OfficialRelease(archive=b"x", signature=good.signature, display_name={}, summary={}))


async def test_exported_data_is_kept_in_owner_library() -> None:
    """假宿主的导出件按主人存，别的主人拿不到。"""
    host = FakeOwnerPluginHost(lambda: datetime(2026, 12, 7, tzinfo=UTC),
                               official_keys=[OFFICIAL_PUBLIC])
    a, b = scope_for("own_a"), scope_for("own_b")
    archive, raw = plugin_archive()
    await host.install(a, archive, signature=sign(archive, raw))
    host.put_data(a, "example.search.web", {"k": 1})
    result = await host.uninstall(a, "example.search.web", data_action="export")
    assert host.exported(a, result["export_ref"]) == {"k": 1}
    with pytest.raises(NotFoundError):
        host.exported(b, result["export_ref"])


def test_plugin_events_registered_and_strict() -> None:
    """五个 ``plugins.*`` 事件都已登记；多余字段、超长提醒、未知来源都拒收。"""
    import_event_modules()
    names = ("MarketRiskPending", "PluginInstalled", "PluginToggled", "PluginRolledBack",
             "PluginUninstalled")
    models = {name: registered(f"plugins.{name}") for name in names}
    models["PluginInstalled"].model_validate(
        {"plugin_id": "p", "version": "1.0.0", "source": "official_market"})
    models["PluginUninstalled"].model_validate(
        {"plugin_id": "p", "version": "1.0.0", "source": "builtin", "data_action": "export"})
    models["MarketRiskPending"].model_validate(
        {"install_token": "t", "plugin_id": "p", "version": "1.0.0",
         "warnings": ["not_from_official_market"]})
    bad = [("PluginInstalled", {"plugin_id": "p", "version": "1", "source": "nowhere"}),
           ("PluginToggled", {"plugin_id": "p", "version": "1", "source": "builtin",
                              "enabled": True, "extra": 1}),
           ("MarketRiskPending", {"install_token": "t", "plugin_id": "p", "version": "1",
                                  "warnings": ["x" * 201]}),
           ("PluginRolledBack", {"plugin_id": "p", "version": "1", "source": "builtin"})]
    for name, payload in bad:
        with pytest.raises(ValidationError):
            models[name].model_validate(payload)
