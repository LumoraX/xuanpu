"""第三版的接线与安全边界守门测试（W4-0 契约稿第 10.2、13.1 节；W4-0b 计划 Task 8）。

验证：
1. ``test_v3_all_on_composes``：``v1/v2/v3`` 与全部段全开，配合补齐模块 ``compose_all`` 成功，
   12 个第三版端口齐备、真闸门切到 ``table="v3"``、命令总线开着 ``v3=True``、每条命令都有表单与
   效应、``SealKey`` 不进端口表；
2. ``test_v3_off_registers_nothing_new``：``v3=False`` 时跑全量 ``lane_modules()`` 与剔除 7 个
   ``V3_MODULES`` 后的命令、查询、事件处理器、端口集合逐个相同，12 个第三版端口一个都不在；
3. ``test_owner_only_v3_commands_denied``：契约稿第 10.2、12.2 节全部只许主人/管理员的命令放进
   ``StewardSection.butler_commands`` 均被拒绝；
4. ``test_no_cross_owner_storage_backdoor``：AST 扫描 ``server/contexts/`` 与 ``plugins/``，禁止
   绕过 ``ScopeIssuer`` 直接构造 ``Scope(...)``、用 ``replace(..., owner_id=...)`` 偷换主人，或
   直接构造 ``Actor("owner", ...)`` 伪造主人执行者。
"""

from __future__ import annotations

import ast
import base64
from pathlib import Path
from typing import TYPE_CHECKING

import pytest
from pydantic import ValidationError

from server.composition import Composer, compose_all, lane_modules
from server.contexts.evolution.api import EvolutionApi
from server.contexts.governance.application.gate_service import GovernedGate
from server.contexts.governance.compartments_api import CompartmentsApi
from server.contexts.organization.api import OrganizationApi
from server.kernel.commands import CommandBus, InMemoryCommandBus
from server.kernel.config import ServerConfig
from server.kernel.config_sections.steward import StewardSection
from server.kernel.config_sections.v2 import V2_SEGMENTS
from server.kernel.config_sections.v3 import V3_SEGMENTS
from server.kernel.federation.ports import (
    FederationIdentity,
    FederationInbox,
    FederationOutbox,
    MembershipRegistry,
)
from server.kernel.gate.ports import EffectClass, Gate
from server.kernel.gate.seal import SealKey
from server.kernel.plugins.ports import (
    MarketCatalogPort,
    OwnerPluginHost,
    SandboxTestRunner,
)
from server.kernel.scope import CompartmentAccess, OrgAdminVerifier

if TYPE_CHECKING:
    from collections.abc import Iterable

ROOT = Path(__file__).resolve().parents[2]
KEY = base64.b64encode(b"k" * 32).decode()
FILLER = "tests.fakes.composition_filler"
V3_MODULES = frozenset(f"server.composition.{name}" for name in V3_SEGMENTS)
"""第 4 波七条线的组合模块（段名与模块名相同）。"""

V3_PORTS: tuple[type[object], ...] = (
    OrgAdminVerifier,
    CompartmentAccess,
    FederationIdentity,
    FederationOutbox,
    FederationInbox,
    MembershipRegistry,
    OrganizationApi,
    CompartmentsApi,
    MarketCatalogPort,
    OwnerPluginHost,
    SandboxTestRunner,
    EvolutionApi,
)
"""第三版经 W4-0 冻结并由补齐模块接上的十二个端口（``BrowserSandboxPort`` 除外）。"""

OWNER_ONLY_V3 = (
    "federation.issue_invite",
    "federation.accept_invite",
    "federation.leave",
    "organization.create",
    "organization.upsert_seat",
    "organization.handover_seat",
    "organization.set_goal",
    "organization.retire_goal",
    "organization.upsert_rule",
    "organization.subscribe_event",
    "compartments.exit",
    "market.install_official",
    "market.install_external",
    "plugins.toggle",
    "plugins.rollback",
    "plugins.uninstall",
    "evolution.approve_proposal",
    "evolution.reject_proposal",
    "evolution.rollback_capability",
    "evolution.share_conversation",
)
"""契约稿第 10.2、12.2 节全部只许主人或组织唯一管理员执行的第三版命令。"""

SCOPE_CONSTRUCT_ALLOWED = frozenset({
    # 关系版图重建只在同一主人内按断言原隔间切隔间，严格保留 scope.owner_id 与 scope.actor
    "server/contexts/memory/application/map_rebuild.py",
})
"""允许在 ``server/contexts/`` 里保留同主人、同执行者按隔间构造 ``Scope`` 的白名单文件。"""


def config(*, v3: bool, **segments: bool) -> ServerConfig:
    """显式写明第一、二、三版开关的配置（不受 ``XUANPU_TEST_V3`` 环境变量改变默认值的影响）。"""
    v2_sections = {name: {"enabled": True} for name in V2_SEGMENTS}
    v3_sections = {name: {"enabled": segments.get(name, True)} for name in V3_SEGMENTS}
    return ServerConfig.model_validate({
        "data_dir": "/var/lib/xuanpu",
        "root_key_hash": "a" * 64,
        "master_keys": {"k1": KEY},
        "primary_master_key": "k1",
        "v1": {"enabled": True, "test_auth": True},
        "v2": {"enabled": True, **v2_sections},
        "v3": {"enabled": v3, **v3_sections},
    })


def all_v3_on() -> Composer:
    """全部真组合模块加补齐模块，第一、二、三版与全部段全开。"""
    return compose_all(config(v3=True), modules=[*lane_modules(), FILLER])


def handler_names(composer: Composer) -> set[str]:
    """登记的事件处理器名。"""
    return {binding.name for binding in composer._events}


# ---- 1. 第三版全开组合 ----


def test_v3_all_on_composes() -> None:
    """全开：组合成功，12 个新端口齐备、真闸门用 ``table="v3"``、总线开 ``v3``、命令都有表单与效应。"""
    composer = all_v3_on()
    ports = composer.ports()
    for port in V3_PORTS:
        assert port in ports, port.__name__

    gate = composer.port(Gate)
    assert isinstance(gate, GovernedGate)
    assert gate._table == "v3"

    bus = composer.port(CommandBus)
    assert isinstance(bus, InMemoryCommandBus)
    assert bus._v3 is True

    assert SealKey not in ports
    assert not any(isinstance(impl, SealKey) for impl in ports.values())

    commands = composer.commands()
    assert commands
    for name, spec in commands.items():
        assert spec.form, name
        assert isinstance(spec.effect, EffectClass), name


# ---- 2. 第三版关着：零登记 ----


def test_v3_off_registers_nothing_new() -> None:
    """``v3=False``：命令、查询、事件处理器、端口集合与剔除 7 个第三版模块完全相等，无新端口。"""
    full = compose_all(config(v3=False), modules=[*lane_modules(), FILLER])
    without_v3 = compose_all(
        config(v3=False),
        modules=[*(m for m in lane_modules() if m not in V3_MODULES), FILLER],
    )
    assert set(full.commands()) == set(without_v3.commands())
    assert set(full.queries()) == set(without_v3.queries())
    assert handler_names(full) == handler_names(without_v3)
    assert set(full.ports()) == set(without_v3.ports())
    for port in V3_PORTS:
        assert port not in full.ports(), port.__name__
    gate = full.port(Gate)
    assert isinstance(gate, GovernedGate)
    assert gate._table == "v2"
    bus = full.port(CommandBus)
    assert isinstance(bus, InMemoryCommandBus)
    assert bus._v3 is False


# ---- 3. 管家拒绝清单覆盖全部只许主人/管理员命令 ----


@pytest.mark.parametrize("command", OWNER_ONLY_V3)
def test_owner_only_v3_commands_denied(command: str) -> None:
    """契约稿第 10.2、12.2 节全部只许主人/管理员的命令放进 ``StewardSection`` 必被拒。"""
    with pytest.raises(ValidationError, match=command):
        StewardSection(butler_commands=(command,))


def test_v3_default_butler_commands_accepted() -> None:
    """第三版各段默认开放给管家的命令均不在拒绝清单里。"""
    cmds = config(v3=True).v3.butler_commands()
    assert cmds == ("organization.dispatch_seat", "compartments.respond_assignment")
    section = StewardSection(butler_commands=cmds)
    assert section.butler_commands == cmds


# ---- 4. AST 守门：禁止跨主人伪造 Scope / Actor("owner", ...) ----


def _python_files(root: Path, *bases: str) -> Iterable[Path]:
    """``root`` 下指定目录的全部 ``.py`` 文件（不含缓存目录）。"""
    for base in bases:
        base_dir = root / base
        if not base_dir.exists():
            continue
        for path in sorted(base_dir.rglob("*.py")):
            if "__pycache__" not in path.parts:
                yield path


def _call_name(node: ast.Call) -> str | None:
    """取调用目标的短名（``Name.id`` 或 ``Attribute.attr``）。"""
    if isinstance(node.func, ast.Name):
        return node.func.id
    if isinstance(node.func, ast.Attribute):
        return node.func.attr
    return None


def _is_owner_actor_call(node: ast.Call) -> bool:
    """是否直接构造 ``Actor("owner", ...)`` 或 ``Actor(kind="owner", ...)``。"""
    if _call_name(node) != "Actor":
        return False
    if node.args and isinstance(node.args[0], ast.Constant) and node.args[0].value == "owner":
        return True
    return any(
        kw.arg == "kind" and isinstance(kw.value, ast.Constant) and kw.value.value == "owner"
        for kw in node.keywords
    )


def _is_same_owner_scope_call(node: ast.Call) -> bool:
    """白名单文件里的 ``Scope(...)`` 仍必须保留原 ``*.owner_id`` 与 ``*.actor``。"""
    if len(node.args) < 3:
        return False
    first, third = node.args[0], node.args[2]
    same_owner = isinstance(first, ast.Attribute) and first.attr == "owner_id"
    same_actor = isinstance(third, ast.Attribute) and third.attr == "actor"
    return same_owner and same_actor


def _scan_file_backdoors(rel: str, tree: ast.AST) -> list[str]:
    """检查单棵语法树里是否存在越界构造 ``Scope``、偷换 ``owner_id`` 或伪造主人执行者。"""
    hits: list[str] = []
    for node in ast.walk(tree):
        if not isinstance(node, ast.Call):
            continue
        name = _call_name(node)
        if name == "Scope":
            if rel in SCOPE_CONSTRUCT_ALLOWED and _is_same_owner_scope_call(node):
                continue
            hits.append(f"{rel}:{node.lineno}: 直接构造 Scope")
        elif name == "replace" and any(kw.arg == "owner_id" for kw in node.keywords):
            hits.append(f"{rel}:{node.lineno}: replace 改写 owner_id")
        elif _is_owner_actor_call(node):
            hits.append(f"{rel}:{node.lineno}: 直接构造 Actor('owner', ...)")
    return hits


def cross_owner_backdoors(root: Path) -> list[str]:
    """扫描 ``server/contexts/`` 与 ``plugins/``，返回全部跨主人 ``Scope`` 后门违规行。"""
    violations: list[str] = []
    for path in _python_files(root, "server/contexts", "plugins"):
        rel = path.relative_to(root).as_posix()
        tree = ast.parse(path.read_text(encoding="utf-8"))
        violations.extend(_scan_file_backdoors(rel, tree))
    return violations


def test_no_cross_owner_storage_backdoor() -> None:
    """仓内 ``server/contexts/`` 与 ``plugins/`` 不存在绕过 ``ScopeIssuer`` 的跨主人后门。"""
    assert cross_owner_backdoors(ROOT) == []


def test_backdoor_check_catches_stray_scope_and_actor(tmp_path: Path) -> None:
    """AST 守门本身有效：直接构造 ``Scope``、``replace(..., owner_id=...)`` 与 ``Actor('owner', ...)`` 均被抓出。"""
    bad_scope = tmp_path / "server/contexts/organization/bad_scope.py"
    bad_scope.parent.mkdir(parents=True)
    bad_scope.write_text(
        "from server.kernel.scope import Scope, Compartment, Actor, OwnerId\n"
        "def f():\n"
        "    return Scope(OwnerId('own_other'), Compartment.private(), Actor('butler', 'b'))\n",
        encoding="utf-8",
    )
    bad_replace = tmp_path / "server/contexts/organization/bad_replace.py"
    bad_replace.write_text(
        "from dataclasses import replace\n"
        "def f(scope, other):\n"
        "    return replace(scope, owner_id=other)\n",
        encoding="utf-8",
    )
    bad_plugin = tmp_path / "plugins/evil/plugin.py"
    bad_plugin.parent.mkdir(parents=True)
    bad_plugin.write_text(
        "from server.kernel.scope import Actor\n"
        "def f():\n"
        "    return Actor('owner', 'own_victim')\n",
        encoding="utf-8",
    )
    good = tmp_path / "server/contexts/steward/good.py"
    good.parent.mkdir(parents=True)
    good.write_text(
        "from server.kernel.scope import Actor\n"
        "def f(scope):\n"
        "    return scope.as_actor(Actor('butler', 'butler'))\n",
        encoding="utf-8",
    )
    hits = cross_owner_backdoors(tmp_path)
    assert len(hits) == 3
    assert any("bad_scope.py" in h for h in hits)
    assert any("bad_replace.py" in h for h in hits)
    assert any("plugins/evil/plugin.py" in h for h in hits)
