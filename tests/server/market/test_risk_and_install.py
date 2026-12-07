"""非市场包风险二次确认 0 绕过、依赖拓扑安装与闸门 R1 拦截测试（M1 验收第 2、5 条）。"""

from __future__ import annotations

import json
from datetime import UTC, datetime, timedelta
from typing import TYPE_CHECKING

import pytest

from server.kernel.commands import InMemoryCommandBus
from server.kernel.commands_deferred import DocumentDeferredStore
from server.kernel.config_sections.v3_market import MarketSection
from server.kernel.errors import NotFoundError, PermissionDeniedError
from server.kernel.events.registry import registered
from server.kernel.gate.seal import SealKey
from server.kernel.plugins import events as _plugin_events  # noqa: F401
from server.kernel.plugins.market_v3.commands import MarketCommands, command_specs, query_specs
from server.kernel.plugins.market_v3.crypto import signature_to_dict
from server.kernel.plugins.market_v3.deps_resolver import resolve_install_order
from server.kernel.plugins.market_v3.errors import (
    PluginUnsafeError,
    RiskAcceptanceRequiredError,
    SignatureTamperedError,
)
from server.kernel.plugins.market_v3.service import MarketCatalogService
from server.kernel.scope import EXTERNAL_LABEL, Actor, Compartment, OwnerId, Scope
from server.kernel.storage.memory import MemoryStorage
from tests.contracts.market_suite import (
    OFFICIAL_PUBLIC,
    plugin_archive,
    sign,
)
from tests.fakes.gate import FakeUndo, TableGate
from tests.fakes.models import FakeBudget
from tests.fakes.plugins import FakeOwnerPluginHost
from tests.fakes.scheduler import FakeClock
from tests.fakes.scope import scope_for

if TYPE_CHECKING:
    from pathlib import Path

A = scope_for("own_a")
B = scope_for("own_b")
BUTLER_A = A.as_actor(Actor("butler", "butler"))
ORG_ADMIN = Scope(OwnerId("own_org1"), Compartment.private(), Actor("owner", "own_a"))


class _Clock:
    """可拨动的测试时钟。"""

    def __init__(self, start: datetime) -> None:
        self.now = start

    def __call__(self) -> datetime:
        return self.now


def _write_pkg_to_mirror(
    mirror_dir: Path,
    plugin_id: str,
    version: str,
    *,
    kind: str = "skill",
    uses: list[str] | None = None,
    name: str = "技能",
) -> None:
    """往离线镜像目录写入一个官方签名包及其依赖元数据。"""
    mirror_dir.mkdir(parents=True, exist_ok=True)
    archive, raw = plugin_archive(plugin_id, version, kind=kind, name=name)
    sig = sign(archive, raw, eval_score=0.95)
    stem = mirror_dir / f"{plugin_id}-{version}"
    stem.with_suffix(".zip").write_bytes(archive)
    stem.with_suffix(".sig.json").write_text(
        json.dumps(signature_to_dict(sig), ensure_ascii=False), encoding="utf-8"
    )
    stem.with_suffix(".meta.json").write_text(
        json.dumps(
            {"display_name": {"zh-CN": name}, "summary": {"zh-CN": name}, "uses": uses or []},
            ensure_ascii=False,
        ),
        encoding="utf-8",
    )


# ---- 1. 非官方包风险确认 0 绕过 ----


async def test_external_plugin_risk_confirmation_flow() -> None:
    """无令牌或未确认抛 409；管家或他人令牌抛 403；过期抛 403；本人确认成功落 external_confirmed。"""
    clock = _Clock(datetime(2026, 12, 7, 10, 0, tzinfo=UTC))
    storage = MemoryStorage()
    host = FakeOwnerPluginHost(clock, official_keys=[OFFICIAL_PUBLIC])
    cfg = MarketSection(index_url="", official_public_keys=(OFFICIAL_PUBLIC,))
    svc = MarketCatalogService(cfg, storage=lambda: storage, clock=clock, host=lambda: host)

    archive, _ = plugin_archive("third.tool.calc", "1.0.0", network=("api.calc.example",))

    # 1) 直调无 risk_token / risk_accepted=False → 409 risk_acceptance_required
    with pytest.raises(RiskAcceptanceRequiredError) as exc:
        await svc.install_external(A, archive=archive, risk_accepted=False)
    assert exc.value.code == "risk_acceptance_required"
    assert exc.value.status == 409

    # 2) 预检产出 InstallRiskReport + risk_token + MarketRiskPending 事件 + MarketRiskCard
    inspected = await svc.inspect_for_owner(A, archive)
    assert inspected.report.requires_risk_acceptance is True
    assert inspected.risk_token is not None
    assert inspected.card is not None
    assert inspected.card["kind"] == "market_risk"
    assert inspected.card["install_token"] == inspected.risk_token
    events = await storage.read(A, types={"plugins.MarketRiskPending"})
    assert len(events) == 1
    assert events[0].payload["install_token"] == inspected.risk_token
    registered("plugins.MarketRiskPending").model_validate(events[0].payload)

    # 3) 带 risk_token 但 risk_accepted=False → 409
    with pytest.raises(RiskAcceptanceRequiredError):
        await svc.install_external(A, risk_token=inspected.risk_token, risk_accepted=False)

    # 4) 管家执行者带有效 risk_token → 403
    with pytest.raises(PermissionDeniedError):
        await svc.install_external(BUTLER_A, risk_token=inspected.risk_token, risk_accepted=True)

    # 5) 另一位主人 B 拿 A 的 risk_token → 403
    with pytest.raises(PermissionDeniedError):
        await svc.install_external(B, risk_token=inspected.risk_token, risk_accepted=True)

    # 6) 替换不同归档字节配原 risk_token → 400 signature_tampered
    other_archive, _ = plugin_archive("third.tool.calc", "1.0.0", body="print('hacked')\n")
    with pytest.raises(SignatureTamperedError):
        await svc.install_external(
            A, risk_token=inspected.risk_token, archive=other_archive, risk_accepted=True
        )

    # 7) 本人带有效 risk_token + risk_accepted=True → 安装成功，source="external_confirmed"
    installed = await svc.install_external(
        A, risk_token=inspected.risk_token, risk_accepted=True
    )
    assert installed.plugin_id == "third.tool.calc"
    assert installed.source == "external_confirmed"

    # 8) 令牌一次性消费，不可重放 → 403
    with pytest.raises(PermissionDeniedError):
        await svc.install_external(A, risk_token=inspected.risk_token, risk_accepted=True)

    # 9) 超 15 分钟过期 → 403
    inspected2 = await svc.inspect_for_owner(B, archive)
    assert inspected2.risk_token is not None
    clock.now += timedelta(minutes=16)
    with pytest.raises(PermissionDeniedError):
        await svc.install_external(B, risk_token=inspected2.risk_token, risk_accepted=True)


async def test_org_admin_can_install_external_plugin() -> None:
    """经 ``ScopeIssuer.org_admin`` 签发的组织管理员作用域允许确认安装外部插件。"""
    clock = _Clock(datetime(2026, 12, 7, 10, 0, tzinfo=UTC))
    storage = MemoryStorage()
    host = FakeOwnerPluginHost(clock, official_keys=[OFFICIAL_PUBLIC])
    cfg = MarketSection(index_url="", official_public_keys=(OFFICIAL_PUBLIC,))
    svc = MarketCatalogService(cfg, storage=lambda: storage, clock=clock, host=lambda: host)

    archive, _ = plugin_archive("third.org.helper", "1.0.0")
    inspected = await svc.inspect_for_owner(ORG_ADMIN, archive)
    assert inspected.risk_token is not None
    installed = await svc.install_external(
        ORG_ADMIN, risk_token=inspected.risk_token, risk_accepted=True
    )
    assert installed.source == "external_confirmed"


# ---- 2. 依赖拓扑排序与环检测 ----


def test_deps_resolver_topological_and_cycle_detection() -> None:
    """依赖库先于匠人安装；检测到环抛 ``PluginUnsafeError``；缺依赖抛 ``NotFoundError``。"""
    graph = {
        "artisan.report": ["skill.chart", "skill.text"],
        "skill.chart": ["skill.base"],
        "skill.text": ["skill.base"],
        "skill.base": [],
    }
    order = resolve_install_order("artisan.report", graph)
    assert order.index("skill.base") < order.index("skill.chart")
    assert order.index("skill.base") < order.index("skill.text")
    assert order[-1] == "artisan.report"

    with pytest.raises(PluginUnsafeError) as exc:
        resolve_install_order("a", {"a": ["b"], "b": ["a"]})
    assert exc.value.code == "plugin_unsafe"

    with pytest.raises(NotFoundError):
        resolve_install_order("a", {"a": ["missing"]})


async def test_install_official_resolves_uses_in_order(tmp_path: Path) -> None:
    """一键官方安装按拓扑序先装依赖技能库再装目标匠人。"""
    clock = _Clock(datetime(2026, 12, 7, 10, 0, tzinfo=UTC))
    storage = MemoryStorage()
    host = FakeOwnerPluginHost(clock, official_keys=[OFFICIAL_PUBLIC])
    _write_pkg_to_mirror(tmp_path, "example.skill.base", "1.0.0", kind="skill", name="基础技能")
    _write_pkg_to_mirror(
        tmp_path,
        "example.artisan.writer",
        "1.0.0",
        kind="artisan",
        uses=["example.skill.base"],
        name="写作匠人",
    )
    cfg = MarketSection(
        index_url="",
        official_public_keys=(OFFICIAL_PUBLIC,),
        mirror_dirs=(tmp_path,),
    )
    svc = MarketCatalogService(cfg, storage=lambda: storage, clock=clock, host=lambda: host)
    installed = await svc.install_official(A, "example.artisan.writer")
    assert [p.plugin_id for p in installed] == ["example.skill.base", "example.artisan.writer"]
    assert all(p.source == "official_market" for p in installed)


# ---- 3. 经命令总线走闸门 R1 拦截外来内容染污 ----


async def test_command_bus_r1_blocks_external_tainted_install(tmp_path: Path) -> None:
    """外来内容染污时，``market.install_official`` 因 ``touches={'plugin'}`` 被闸门 R1 硬拒。"""
    clock = _Clock(datetime(2026, 12, 7, 10, 0, tzinfo=UTC))
    storage = MemoryStorage()
    host = FakeOwnerPluginHost(clock, official_keys=[OFFICIAL_PUBLIC])
    _write_pkg_to_mirror(tmp_path, "example.skill.safe", "1.0.0", kind="skill", name="安全技能")
    cfg = MarketSection(
        index_url="",
        official_public_keys=(OFFICIAL_PUBLIC,),
        mirror_dirs=(tmp_path,),
    )
    svc = MarketCatalogService(cfg, storage=lambda: storage, clock=clock, host=lambda: host)
    key = SealKey()
    gate = TableGate(FakeBudget(), table="v3", clock=clock, seal_key=key)
    fake_clock = FakeClock(datetime(2026, 12, 7, 10, 0, tzinfo=UTC))
    bus = InMemoryCommandBus(
        gate,
        deferred=DocumentDeferredStore(lambda: storage, clock=clock),
        clock=clock,
        seal_key=key,
        v2=True,
        v3=True,
        blobs=lambda: storage.blobs,
    )
    undo = FakeUndo(fake_clock, bus)
    cmds = MarketCommands(service=lambda: svc, storage=lambda: storage, undo=lambda: undo)
    for spec in command_specs(cmds):
        bus.register(spec)
    for q in query_specs(cmds):
        bus.register_query(q)

    # 外来染污 → R1 硬拒
    blocked = await bus.dispatch(
        A,
        "market.install_official",
        {"plugin_id": "example.skill.safe"},
        labels=(EXTERNAL_LABEL,),
    )
    assert blocked.ok is False
    assert blocked.decision_id is not None
    assert await host.list_installed(A) == []

    # 主人干净发起 → 放行并带撤回句柄（反向为 plugins.uninstall）
    allowed = await bus.dispatch(A, "market.install_official", {"plugin_id": "example.skill.safe"})
    assert allowed.ok is True
    assert allowed.undo is not None
    assert len(await host.list_installed(A)) == 1
