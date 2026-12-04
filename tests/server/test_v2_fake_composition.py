"""组合用的假实现接上第二版端口（W3-0 契约稿第 11.2、12.2 节）。

``fake_ports(v2=True)`` 另交出八个新端口，``Gate`` 换成第二版表的 ``TableGate``；长期授权的
``GrantsApi`` 与 ``GrantLookup`` 是同一个 ``FakeGrantsApi``，并与闸门共用同一份存储——闸门在 R11
记授权用到时开的事务落在授权所在的存储上，组合起来 R11 才放得出来。
"""

from __future__ import annotations

import base64
from typing import Any, cast

import pytest

from server.composition import compose_all
from server.contexts.governance.api import GrantsApi
from server.kernel.config import ServerConfig
from server.kernel.connectors.outbound import OutboundDirectory
from server.kernel.connectors.web import WebReader
from server.kernel.gate.ports import Gate, GrantLookup, OwnerWords, SilencePlanner
from server.kernel.models.ports import Embedder
from server.kernel.storage.ports import Storage
from server.kernel.storage.vector import VectorIndex
from tests.contracts.grants_suite import A, draft_for, req
from tests.fakes.composition import OC_COMMANDS, fake_ports
from tests.fakes.gate import TableGate
from tests.fakes.outbound import FakeOutboundDirectory

KEY = base64.b64encode(b"k" * 32).decode()
NEW_PORTS: set[type[Any]] = {OutboundDirectory, WebReader, Embedder, VectorIndex, GrantsApi,
                             GrantLookup, SilencePlanner, OwnerWords}


def config_with(*, v1: bool, v2: bool) -> ServerConfig:
    """第一版、第二版开关都显式写明的配置（不受测试开关改默认值的影响）。"""
    return ServerConfig.model_validate({
        "data_dir": "/var/lib/xuanpu", "root_key_hash": "a" * 64,
        "master_keys": {"k1": KEY}, "primary_master_key": "k1",
        "v1": {"enabled": v1}, "v2": {"enabled": v2}})


def test_v2_off_ports_unchanged() -> None:
    """缺省（第二版关）不交出任何新端口，闸门仍是第一版表。"""
    ports = fake_ports()
    assert not (set(ports) & NEW_PORTS)
    gate = cast("TableGate", ports[Gate])
    assert gate._v2 is None


def test_v2_on_adds_ports_and_shares_grants() -> None:
    """第二版开着：八个新端口都在，授权的两个端口是同一个实现。"""
    ports = fake_ports(v2=True)
    assert NEW_PORTS <= set(ports) and ports[GrantsApi] is ports[GrantLookup]
    assert len(OC_COMMANDS) == 4
    assert all(name.startswith("outbound.") for name in OC_COMMANDS)


async def test_v2_gate_r11_allows_with_shared_grants() -> None:
    """组合后 R11 放得出来：闸门问到同一份授权，在授权所在的存储里记下用到。"""
    ports = fake_ports(v2=True)
    grants = cast("GrantsApi", ports[GrantsApi])
    gate = cast("TableGate", ports[Gate])
    assert gate._v2 is not None
    proposed = await grants.propose(A, draft_for())
    grant = await grants.confirm(A, proposed.id)
    decision = await gate.decide(req())
    assert (decision.verdict, decision.basis, decision.grant_id) == ("allow", "grant", grant.id)
    assert gate.grant_used == [("own_a", decision.decision_id)]
    assert [u.decision_id for u in await grants.uses(A, grant.id)] == [decision.decision_id]


def test_table_gate_storage_kwarg_rules() -> None:
    """``storage`` 只给第二版表；第一版表给了照规矩抛 ``ValueError``。"""
    ports = fake_ports()
    storage = cast("Storage", ports[Storage])
    with pytest.raises(ValueError, match="第一版"):
        TableGate(cast("Any", None), storage=storage)


def test_compose_all_with_fakes_when_v2_on() -> None:
    """配置开了第二版，``compose_all`` 经假实现模块接上新端口。"""
    composer = compose_all(config_with(v1=True, v2=True), modules=["tests.fakes.composition"])
    assert isinstance(composer.port(OutboundDirectory), FakeOutboundDirectory)
    assert composer.port(GrantsApi) is composer.port(GrantLookup)


@pytest.mark.v2_off
def test_compose_all_with_fakes_default_has_no_v2_ports() -> None:
    """配置不写第二版（默认关）：组合根里没有新端口。"""
    data = config_with(v1=True, v2=False).model_dump()
    del data["v2"]
    composer = compose_all(ServerConfig.model_validate(data),
                           modules=["tests.fakes.composition"])
    assert not (set(composer.ports()) & NEW_PORTS)


def test_filler_fills_v2_ports_when_on() -> None:
    """补端口的模块在第二版开着时也补上新端口。"""
    composer = compose_all(config_with(v1=True, v2=True),
                           modules=["tests.fakes.composition_filler"])
    assert isinstance(composer.port(OutboundDirectory), FakeOutboundDirectory)


def test_filler_no_v2_ports_when_off() -> None:
    """第二版显式关着时，补端口的模块不补新端口。"""
    composer = compose_all(config_with(v1=True, v2=False),
                           modules=["tests.fakes.composition_filler"])
    assert not (set(composer.ports()) & NEW_PORTS)
