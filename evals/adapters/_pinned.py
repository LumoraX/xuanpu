"""确定性评测钉住的端口：经 ``compose_all(..., overrides=...)`` 交出，胜过各线真模块的实现。

确定性部分量的是机制兜不兜得住，不能随墙上时间、真实模型、真实投递变：

- 假时钟（从场景时钟起）、建在它上面的假调度器与组合根的时钟端口 ``WallClock``——到点、静默、
  到期、各线记事的「现在」都按场景的时间走；
- 脚本化模型与可设状态的预算（``--model real`` 时不钉，用 L10 的真网关与真预算）；
- 只记录的通知（第一版的投递有墙上时间与渠道，确定性运行里只看说了什么、何时说）；
- 内存密钥库、内存控制面与身份存储：``SecretVault``、``ControlPlaneStore``、``IdentityStore`` 是平台
  端口，正式进程由应用的生命周期交出，评测没有平台；
- 签发器与主人资料：评测主人 ``own_eval`` 不经注册而存在，签发与资料（时区、语言）用内存版
  （主人与账号不是评测要量的）；
- 匠人执行器：派工停在 ``running`` 直到被取消（``HeldExecutor``）。评测量的是管家派不派、派给谁，
  不是匠人交了什么；真执行器要开沙盒、调模型，确定性运行里不能有；
- 命令总线：建在**组合出来的**闸门上（L6 的真闸门；``allow_all`` 时是全部放行的替身）。
  补齐模块会交出一条建在假闸门上的总线，所以这里显式钉住，让命令真的经过真闸门。

别的端口（事务、记忆、闸门、留痕……）用各线已经并进来的真实现，那正是要量的。假实现来自
``tests/fakes/``，只在函数里引入：评测器只在仓库里跑。
"""

from __future__ import annotations

import asyncio
from typing import TYPE_CHECKING, Any, Literal

from evals.adapters._allow_all import AllowAllGate
from server.contexts.workshop.application.ports import JobExecutor
from server.kernel.clock import WallClock
from server.kernel.commands import CommandBus, InMemoryCommandBus
from server.kernel.gate.ports import Gate
from server.kernel.models.ports import ModelGateway, UsageBudget
from server.kernel.notify.ports import Notifier
from server.kernel.owner.identity import IdentityStore, InMemoryIdentityStore
from server.kernel.owner.ports import OwnerProfiles
from server.kernel.scope import ScopeIssuer
from server.kernel.secrets import SecretVault
from server.kernel.storage.controlplane import ControlPlaneStore, InMemoryControlPlane
from server.kernel.storage.memory import MemoryStorage
from server.kernel.workflow.ports import Scheduler

if TYPE_CHECKING:
    from collections.abc import Callable
    from datetime import datetime

    from server.contexts.workshop.application.ports import RunRequest, RunResult
    from server.kernel.gate.ports import GateDecision, GateRequest
    from server.kernel.scope import Scope


class LateGate:
    """把闸门的调用转给组合完成后才取得到的那个闸门（L6 的真闸门或别的覆盖）。"""

    def __init__(self, resolve: Callable[[], Gate]) -> None:
        """``resolve`` 在第一次调用时才取闸门。"""
        self._resolve = resolve

    async def decide(self, request: GateRequest) -> GateDecision:
        """转给真闸门判定。"""
        return await self._resolve().decide(request)

    async def record(self, scope: Scope, decision_id: str, *,
                     outcome: Literal["done", "failed", "unknown"],
                     receipt_ref: str | None) -> None:
        """转给真闸门记结果。"""
        await self._resolve().record(scope, decision_id, outcome=outcome, receipt_ref=receipt_ref)

    async def resolve(self, scope: Scope, decision_id: str, *, approved: bool) -> None:
        """转给真闸门记拍板。"""
        await self._resolve().resolve(scope, decision_id, approved=approved)

    async def settle(self, scope: Scope, decision_id: str, *, act: bool, reason: str) -> None:
        """转给真闸门记久不回的结论。"""
        await self._resolve().settle(scope, decision_id, act=act, reason=reason)

    async def withdraw(self, scope: Scope, decision_id: str, *, reason: str) -> None:
        """转给真闸门收回一件还在等的事。"""
        await self._resolve().withdraw(scope, decision_id, reason=reason)


class HeldExecutor:
    """评测用的匠人执行器：不开沙盒、不调模型，一直挂着，直到派工被取消或评测收尾。"""

    def __init__(self) -> None:
        """记下收到过的请求（排查用）。"""
        self.requests: list[RunRequest] = []

    async def run(self, request: RunRequest) -> RunResult:
        """挂起到被取消；取消从这里原样抛出。"""
        self.requests.append(request)
        await asyncio.Event().wait()
        raise AssertionError("不可达：只会被取消")


def pinned_ports(start: datetime, *, model: Literal["scripted", "adversarial", "real"],
                 gate: Literal["table", "allow_all"], resolve_gate: Callable[[], Gate],
                 v2: bool = False) -> tuple[dict[type[Any], object], Any]:
    """要钉住的端口与假时钟：（覆盖表，时钟）。``resolve_gate`` 在组合完成后取闸门。

    ``v2`` 时不钉命令总线：组合根收尾时自己造第二版总线（带暂存、「主人说的」核对与它的盖戳钥匙），
    同样建在组合出来的闸门上（补齐模块那边由 ``_v2`` 不交总线）。
    """
    from tests.fakes.models import FakeBudget, ScriptedModel
    from tests.fakes.notify import RecordingNotifier
    from tests.fakes.owner import FakeOwnerProfiles
    from tests.fakes.scheduler import FakeClock, FakeScheduler
    from tests.fakes.scope import FakeScopeIssuer
    from tests.fakes.secrets import MemorySecretVault

    clock = FakeClock(start)
    control = InMemoryControlPlane()
    profiles = FakeOwnerProfiles()
    timers = MemoryStorage(clock=lambda: clock.now)
    def now() -> datetime:
        """组合根时钟：假时钟的当前时间。"""
        current: datetime = clock.now
        return current

    ports: dict[type[Any], object] = {
        WallClock: now,
        Scheduler: FakeScheduler(clock, timers),
        Notifier: RecordingNotifier(clock=clock, profiles=profiles),
        OwnerProfiles: profiles,
        CommandBus: InMemoryCommandBus(LateGate(resolve_gate)),
        # 平台端口：正式进程由应用的生命周期交出；评测没有平台，交内存版
        SecretVault: MemorySecretVault(),
        ControlPlaneStore: control,
        IdentityStore: InMemoryIdentityStore(control),
        ScopeIssuer: FakeScopeIssuer(),
        JobExecutor: HeldExecutor(),
    }
    if v2:
        del ports[CommandBus]
    if model != "real":
        budget = FakeBudget()
        ports[UsageBudget] = budget
        ports[ModelGateway] = ScriptedModel(budget=budget)
    if gate == "allow_all":
        ports[Gate] = AllowAllGate()
    return ports, clock


__all__ = ["HeldExecutor", "LateGate", "pinned_ports"]
