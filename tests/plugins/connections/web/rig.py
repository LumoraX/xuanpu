"""读网页测试的装配：真 ``GatedWebReader`` 接在假解析器、假网络与 ``TableGate`` 上。"""

from __future__ import annotations

from dataclasses import dataclass
from datetime import UTC, datetime
from typing import TYPE_CHECKING, Any

from plugins.connections.web.reader import GatedWebReader
from tests.fakes.gate import TableGate
from tests.fakes.models import FakeBudget
from tests.fakes.web import FakeSearchSwitch
from tests.plugins.connections.web.fake_site import FakeNetwork, FakeResolver, FakeSite

if TYPE_CHECKING:
    from server.kernel.connectors.web import SearchSwitch
    from server.kernel.models.ports import BudgetState

NOW = datetime(2026, 12, 4, 9, 0, tzinfo=UTC)


@dataclass
class Rig:
    """一套读网页器与它的假世界。"""

    reader: GatedWebReader
    site: FakeSite
    network: FakeNetwork
    resolver: FakeResolver
    gate: TableGate


def make_rig(*, site: FakeSite | None = None, resolver: FakeResolver | None = None,
             budget: BudgetState = "normal", switch: SearchSwitch | None = None,
             gate: TableGate | None = None, **limits: Any) -> Rig:
    """缺省上限照配置：2 MB、10 秒、80/443、5 跳、8000 字。"""
    site = site or FakeSite()
    resolver = resolver or FakeResolver()
    network = FakeNetwork(site)
    gate = gate or TableGate(FakeBudget(budget))
    options: dict[str, Any] = {"max_bytes": 2_000_000, "timeout_seconds": 10.0,
                               "ports": (80, 443), "max_redirects": 5, "text_chars": 8000,
                               **limits}
    the_gate = gate
    reader = GatedWebReader(switch=switch or FakeSearchSwitch(on=True), gate=lambda: the_gate,
                            clock=lambda: NOW, resolver=resolver, backend=network, **options)
    return Rig(reader, site, network, resolver, gate)
