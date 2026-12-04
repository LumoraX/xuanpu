"""第二版的接线（W3-0 契约稿第 11.3 节；W3-0b 计划 Task 16）。

开关 ``v1.enabled``、``v2.enabled`` 与七段全开，组合全部真组合模块，用 ``composition_filler`` 只给
「没交出、也不会有」的端口补假，``compose_all`` 必须成功；并检查命令的表单与效应、OC 命令的
``facts``、管家的拒绝清单、``v2.butler_commands()`` 里没有 OC 命令、发送端口与盖戳钥匙只出现在
白名单里的文件（``ast`` 检查）、「等我」通知的处理器；关着时什么新东西都不登记。另有一例：组合根里
管家的扩展登记表被各轮共用，两位主人并发的两轮各只认自己的扩展工具。
"""

from __future__ import annotations

import ast
import base64
import importlib
from dataclasses import dataclass, field
from pathlib import Path
from typing import TYPE_CHECKING, Any, cast

import anyio
import pytest
from pydantic import BaseModel, ConfigDict, ValidationError

from server.composition import (
    Composer,
    compose_all,
    import_event_modules,
    lane_modules,
)
from server.contexts.steward.application.acting import ButlerActions, StewardOwnerWords
from server.contexts.steward.application.planner import ToolCall
from server.contexts.steward.application.progress import TurnProgress
from server.contexts.steward.application.turn_tools import TurnState
from server.contexts.steward.extensions import (
    PlannerTool,
    ScheduledTurns,
    StewardExtension,
    StewardExtensions,
    TurnHandle,
)
from server.kernel.commands_deferred import DeferredStore
from server.kernel.config import ServerConfig
from server.kernel.config_sections.steward import StewardSection
from server.kernel.config_sections.v2 import V2_SEGMENTS
from server.kernel.gate.policy import OC_EFFECTS
from server.kernel.gate.ports import EffectClass, OwnerWords
from server.kernel.gate.seal import SealKey
from tests.fakes.scope import scope_for
from tests.server.steward.turn_rig import A, rig, say

if TYPE_CHECKING:
    from collections.abc import Iterable, Mapping, Sequence

    from server.contexts.steward.domain.intent import Intent
    from server.kernel.commands import CommandResult
    from server.kernel.scope import Scope

ROOT = Path(__file__).resolve().parents[2]
KEY = base64.b64encode(b"k" * 32).decode()
FILLER = "tests.fakes.composition_filler"
V2_MODULES = frozenset(f"server.composition.{name}" for name in V2_SEGMENTS)
"""第 3 波七条线的组合模块（段名与模块名相同）。"""

SENDERS = frozenset({"MailSender", "MessageSender", "InviteSender", "InviteResponder"})
"""发送端口（契约稿第 7 节）。"""
OUTBOUND_MODULE = "server.kernel.connectors.outbound"
SENDER_IMPORT_ALLOWED = (
    "server/contexts/outbound/",
    "plugins/connections/",
    "server/contexts/connections/application/outbound.py",
    "server/kernel/connectors/outbound.py",
)
"""可以 import 发送端口的位置（契约稿第 7 节；开工前评审 R7）：目录以 ``/`` 结尾，其余是文件。"""

SEAL_ALLOWED = frozenset({
    "server/kernel/gate/seal.py", "server/kernel/commands.py", "server/composition/__init__.py",
    "server/composition/gate.py", "server/contexts/governance/application/gate_service.py",
})
"""出现 ``SealKey`` 或 ``.seal_key()`` 的文件只许这几处（契约稿第 3.1 节「钥匙怎么分」）。"""

OWNER_ONLY = ("grants.create", "silence.update_settings", "notify.remove_push_subscription",
              "memory.unlink", "memory.resolve_contradiction", "outbound.discard_draft",
              "outbound.cancel_invite", "inquiry.cancel")
"""只许主人的命令（契约稿第 12.3 节）：放进管家的允许清单必须被拒。"""


def config(*, v2: bool, **segments: bool) -> ServerConfig:
    """第一版开着（测试认证开）、第二版开关显式写明的配置；七段缺省全开，``segments`` 改某段。"""
    sections = {name: {"enabled": segments.get(name, True)} for name in V2_SEGMENTS}
    return ServerConfig.model_validate({
        "data_dir": "/var/lib/xuanpu", "root_key_hash": "a" * 64,
        "master_keys": {"k1": KEY}, "primary_master_key": "k1",
        "v1": {"enabled": True, "test_auth": True}, "v2": {"enabled": v2, **sections}})


def all_on() -> Composer:
    """全部真组合模块加补齐模块，第二版与七段全开。"""
    return compose_all(config(v2=True), modules=[*lane_modules(), FILLER])


def handler_names(composer: Composer) -> set[str]:
    """登记的事件处理器名。"""
    return {binding.name for binding in composer._events}


# ---- 全开组合 ----


def test_all_on_composes() -> None:
    """全开：收尾成功；到点的一轮、「主人说的」核对（管家的真实现）与暂存三个端口都在。"""
    composer = all_on()
    ports = composer.ports()
    assert ScheduledTurns in ports and DeferredStore in ports
    assert isinstance(ports[OwnerWords], StewardOwnerWords)


def test_every_command_has_form_and_effect() -> None:
    """每条命令都有表单、声明了效应。"""
    commands = all_on().commands()
    assert commands
    for name, spec in commands.items():
        assert spec.form, name
        assert isinstance(spec.effect, EffectClass), name


def test_v2_oc_commands_declare_facts() -> None:
    """效应是对外、承诺的命令都声明了 ``facts`` 钩子（N 线没合时这一集合为空，照样跑）。"""
    for name, spec in all_on().commands().items():
        if spec.effect in OC_EFFECTS:
            assert spec.facts is not None, name


@pytest.mark.parametrize("command", OWNER_ONLY)
def test_owner_only_commands_denied(command: str) -> None:
    """只许主人的命令放进管家的允许清单：配置加载时就拒。"""
    with pytest.raises(ValidationError, match=command):
        StewardSection(butler_commands=(command,))


def test_butler_commands_no_oc() -> None:
    """``v2.butler_commands()`` 里已登记的命令没有对外、承诺的（OC 只经扩展工具派）。"""
    composer = all_on()
    commands = composer.commands()
    for name in composer.v2.butler_commands():
        spec = commands.get(name)
        if spec is not None:
            assert spec.effect not in OC_EFFECTS, name


def test_decision_notice_registered() -> None:
    """全开时「等我」通知的处理器登记了；久不回段关着也照样登记（开工前评审 R5）。"""
    assert "governance.decision_notice" in handler_names(all_on())
    composer = compose_all(config(v2=True, silence=False), modules=[*lane_modules(), FILLER])
    bindings = [b for b in composer._events if b.name == "governance.decision_notice"]
    assert [b.type for b in bindings] == ["governance.DecisionRequested"]


# ---- 关着：零登记 ----


def test_v2_off_registers_nothing_new() -> None:
    """第二版关着：命令、查询、事件处理器与只调第一版那批模块逐个相同，没有扩展、暂存与钥匙。"""
    full = compose_all(config(v2=False), modules=[*lane_modules(), FILLER])
    v1_only = compose_all(config(v2=False),
                          modules=[*(m for m in lane_modules() if m not in V2_MODULES), FILLER])
    assert set(full.commands()) == set(v1_only.commands())
    assert set(full.queries()) == set(v1_only.queries())
    assert handler_names(full) == handler_names(v1_only)
    assert "governance.decision_notice" not in handler_names(full)
    assert full.extensions(StewardExtension) == ()
    for port in (DeferredStore, ScheduledTurns, OwnerWords):
        assert port not in full.ports()
    with pytest.raises(RuntimeError):
        full.seal_key()


# ---- ast：发送端口与盖戳钥匙只在白名单里 ----


def _python_files(root: Path, *bases: str) -> Iterable[Path]:
    """``root`` 下这几个目录里的全部 ``.py``（不含缓存）。"""
    for base in bases:
        for path in sorted((root / base).rglob("*.py")):
            if "__pycache__" not in path.parts:
                yield path


def _imports_senders(tree: ast.AST) -> bool:
    """这棵语法树是否 import 了发送端口（``from … import`` 名字，或经模块属性取）。"""
    module_alias: set[str] = set()
    for node in ast.walk(tree):
        if isinstance(node, ast.ImportFrom):
            names = {alias.name for alias in node.names}
            if node.module == OUTBOUND_MODULE and names & SENDERS:
                return True
            if node.module == "server.kernel.connectors" and "outbound" in names:
                module_alias.update(a.asname or a.name for a in node.names
                                    if a.name == "outbound")
        elif isinstance(node, ast.Import):
            module_alias.update(a.asname or a.name for a in node.names
                                if a.name == OUTBOUND_MODULE)
    if not module_alias:
        return False
    return any(isinstance(node, ast.Attribute) and node.attr in SENDERS
               for node in ast.walk(tree))


def sender_importers(root: Path) -> list[str]:
    """``server/``、``plugins/`` 下 import 了发送端口、又不在白名单里的文件（相对 ``root``）。"""
    found: list[str] = []
    for path in _python_files(root, "server", "plugins"):
        rel = path.relative_to(root).as_posix()
        if rel.startswith(SENDER_IMPORT_ALLOWED):
            continue
        if _imports_senders(ast.parse(path.read_text(encoding="utf-8"))):
            found.append(rel)
    return found


def _mentions_seal(tree: ast.AST) -> bool:
    """语法树里有没有名字 ``SealKey``（含 import 与属性）或 ``.seal_key()`` 调用。"""
    for node in ast.walk(tree):
        if isinstance(node, ast.Name) and node.id == "SealKey":
            return True
        if isinstance(node, ast.Attribute) and node.attr == "SealKey":
            return True
        if isinstance(node, ast.ImportFrom) and any(a.name == "SealKey" for a in node.names):
            return True
        if (isinstance(node, ast.Call) and isinstance(node.func, ast.Attribute)
                and node.func.attr == "seal_key"):
            return True
    return False


def seal_users(root: Path) -> list[str]:
    """``server/``、``plugins/``、``evals/`` 下提到盖戳钥匙、又不在白名单里的文件。"""
    found: list[str] = []
    for path in _python_files(root, "server", "plugins", "evals"):
        rel = path.relative_to(root).as_posix()
        if rel in SEAL_ALLOWED:
            continue
        if _mentions_seal(ast.parse(path.read_text(encoding="utf-8"))):
            found.append(rel)
    return found


def test_senders_imported_only_by_n1_and_plugins() -> None:
    """仓里没有白名单之外 import 发送端口的文件。"""
    assert sender_importers(ROOT) == []


def test_sender_check_catches_stray_import(tmp_path: Path) -> None:
    """检查本身管用：别的上下文里 import ``MailSender``（直接或经模块）都被报出来，白名单里的不报。"""
    stray = tmp_path / "server/contexts/agenda/x.py"
    stray.parent.mkdir(parents=True)
    stray.write_text(f"from {OUTBOUND_MODULE} import MailSender\n", encoding="utf-8")
    via_module = tmp_path / "server/contexts/agenda/y.py"
    via_module.write_text("from server.kernel.connectors import outbound\n"
                          "S = outbound.InviteSender\n", encoding="utf-8")
    allowed = tmp_path / "server/contexts/outbound/send.py"
    allowed.parent.mkdir(parents=True)
    allowed.write_text(f"from {OUTBOUND_MODULE} import MailSender\n", encoding="utf-8")
    assert sender_importers(tmp_path) == ["server/contexts/agenda/x.py",
                                          "server/contexts/agenda/y.py"]


def test_seal_key_only_in_gate_and_bus() -> None:
    """``SealKey``、``.seal_key()`` 只出现在命令总线、闸门与组合根；端口表里没有它。"""
    assert seal_users(ROOT) == []
    composer = all_on()
    assert SealKey not in composer.ports()
    assert not any(isinstance(impl, SealKey) for impl in composer.ports().values())


def test_seal_check_catches_stray_use(tmp_path: Path) -> None:
    """检查本身管用：别处 import ``SealKey`` 或调 ``composer.seal_key()`` 都被报出来。"""
    first = tmp_path / "server/contexts/steward/x.py"
    first.parent.mkdir(parents=True)
    first.write_text("from server.kernel.gate.seal import SealKey\n", encoding="utf-8")
    second = tmp_path / "evals/y.py"
    second.parent.mkdir(parents=True)
    second.write_text("def f(composer):\n    return composer.seal_key()\n", encoding="utf-8")
    (tmp_path / "plugins").mkdir()
    assert seal_users(tmp_path) == ["server/contexts/steward/x.py", "evals/y.py"]


# ---- 组合根里共用的扩展登记表：并发两轮不串 ----


class NoteArgs(BaseModel):
    """``dyn_*`` 的入参。"""

    model_config = ConfigDict(extra="forbid")

    text: str


@dataclass
class PerOwner:
    """按本轮主人给不同工具的扩展：own_a 只有 ``dyn_a``，别人只有 ``dyn_b``；执行时让出一下。"""

    name: str = "dyn"
    handled: list[tuple[str, str]] = field(default_factory=list)

    def rules(self) -> str:
        """一行规则。"""
        return "- dyn 的规则"

    def planner_tools(self, turn: TurnHandle) -> Sequence[PlannerTool]:
        """工具表随本轮主人变。"""
        tool = "dyn_a" if turn.scope.owner_id == "own_a" else "dyn_b"
        return [PlannerTool(tool, "记一笔", NoteArgs)]

    async def handle(self, turn: TurnHandle, tool: str, arguments: BaseModel) -> str:
        """让出一下再记，好让两轮交错。"""
        await anyio.sleep(0.01)
        self.handled.append((turn.scope.owner_id, tool))
        return "记好了"

    async def context(self, scope: Scope, owner_text: str) -> None:
        """不给上下文。"""
        return None

    async def on_intent(self, turn: TurnHandle, intent: Intent) -> None:
        """不说什么。"""
        return None


@dataclass
class _Actions:
    """把手要的派命令入口（本例不派命令）。"""

    async def run(self, scope: Scope, command: str, payload: Mapping[str, Any],
                  **kwargs: Any) -> CommandResult:
        """不该被调。"""
        raise AssertionError("本例不派命令")


def _actions() -> ButlerActions:
    """不派命令的派命令入口（类型上当 ``ButlerActions`` 用）。"""
    return cast("ButlerActions", _Actions())


def composed_with(extension: object) -> Composer:
    """全开组合，在管家的组合模块之后再登记一个扩展（登记表在收尾时才定，与模块先后无关）。"""
    full = config(v2=True)
    composer = Composer(full.v1, server=full, v2=full.v2)
    import_event_modules()
    for path in [*lane_modules(), FILLER]:
        importlib.import_module(path).compose(composer)
    composer.extend(StewardExtension, extension)
    composer.finish()
    return composer


async def test_shared_extensions_concurrent_owners() -> None:
    """组合根里各轮共用一个登记表：两位主人两轮并发，各自只认、只执行本轮给出的扩展工具。"""
    ext = PerOwner()
    composer = composed_with(ext)
    port = composer.port(ScheduledTurns)
    shared = cast("StewardExtensions", port.extensions())
    assert shared is port.extensions()
    assert "- dyn 的规则" in shared.rules()
    r = rig()
    msg = await say(r, "记一笔")
    b_scope = scope_for("own_b")
    turns = {
        "own_a": TurnHandle(TurnState(scope=A, message=msg,
                                      progress=TurnProgress(r.docs, A, msg.id)), _actions()),
        "own_b": TurnHandle(TurnState(scope=b_scope, message=msg,
                                      progress=TurnProgress(r.docs, b_scope, msg.id)),
                            _actions()),
    }
    results: dict[str, tuple[bool, str, str]] = {}

    async def one(owner: str, mine: str, theirs: str) -> None:
        """一轮：给工具、让出、再认工具与执行（自己的执行、另一轮的不执行）。"""
        turn = turns[owner]
        # 只看本例登记的扩展的工具：各线的真扩展（如 grants）也在共用的登记表里
        names = [t["name"] for t in shared.tools(turn) if t["name"].startswith("dyn_")]
        assert names == [mine]
        await anyio.sleep(0.01)
        owns = shared.owns(mine, turn=turn) and not shared.owns(theirs, turn=turn)
        done = await shared.handle(turn, ToolCall("c0", mine, {"text": "x"}, None))
        other = await shared.handle(turn, ToolCall("c1", theirs, {"text": "x"}, None))
        results[owner] = (owns, done, other)

    async with anyio.create_task_group() as tg:
        tg.start_soon(one, "own_a", "dyn_a", "dyn_b")
        tg.start_soon(one, "own_b", "dyn_b", "dyn_a")
    for owner in ("own_a", "own_b"):
        owns, done, other = results[owner]
        assert owns and done == "记好了" and "没有" in other
    assert sorted(ext.handled) == [("own_a", "dyn_a"), ("own_b", "dyn_b")]
