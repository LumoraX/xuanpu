"""对外发送端到端的整机：生产的组合根（第二版与七段全开）只换模型、外部平台与时钟。

``e2e_world()`` 用 ``compose_all(config, modules=[*lane_modules(), 本模块])`` 装好服务端：各线真组合模块
先接上（真 ``GovernedGate`` 第二版表、真 ``DeferredRunner``、管家上下文的真 ``OwnerWords``、真
``OutboundExtension`` 与真 ``LedgerOutboundDirectory``），本模块的 ``compose`` 只给还没人实现的端口补假
（同评测的第二版补齐：不交命令总线，组合根自己造第二版的）。经 ``overrides`` 钉住的只有：

- 确定性端口（评测的 ``pinned_ports``：假时钟、假调度器、只记录的通知、内存密钥库与控制面……）；
- 模型：按真管家规划协议回放脚本的 ``ButlerProtocolModel``；
- 久不回的规划 ``SilencePlanner``：N3 还没并进来（组合模块是空壳，补齐模块交的假规划不给到点时刻），
  换成「24 小时后到点」的 ``DayLater``；到点办不办由测试以管家执行者调 ``Gate.settle``；
- 外部平台：连接侧发送器 ``ChannelSenders`` 换成假发送器（``channels.FakeChannels``），来源目录换成
  只有一本飞书通讯录的 ``FakeSourceDirectory``（老张：``open_id`` 形如 ``ou_…``，邮箱
  ``zhang.wei@example.com``）。

主人是 ``own_a``（与测试认证的 ``X-Test-Owner`` 一致），显示名「陈明」。``E2EWorld.say`` 经组合根交出的
``ConversationApi`` 跑真管家一轮；``settle()`` 等后台的事件处理都办完。
"""

from __future__ import annotations

import base64
from contextlib import asynccontextmanager
from dataclasses import dataclass
from datetime import UTC, datetime, timedelta
from decimal import Decimal
from typing import TYPE_CHECKING, Any, cast

import anyio
import httpx

from evals.adapters._butler_model import ButlerProtocolModel
from evals.adapters._models import REPLY_TOOL
from evals.adapters._pinned import pinned_ports
from server.api import create_app
from server.composition import compose_all, lane_modules
from server.contexts.outbound.application.ports import ChannelSenders
from server.contexts.steward.api import ConversationApi
from server.kernel.commands import CommandBus
from server.kernel.config import ServerConfig
from server.kernel.config_sections.v2 import V2_SEGMENTS
from server.kernel.connectors.sources import SourceDirectory
from server.kernel.events.ports import EventReader
from server.kernel.gate.ports import Gate, SilencePlan, SilencePlanner
from server.kernel.models.ports import ModelGateway, ModelResponse, Usage, UsageBudget
from server.kernel.owner.ports import OwnerProfiles
from server.kernel.scope import Actor, OwnerId, ScopeIssuer
from server.kernel.storage.ports import Storage
from tests.fakes.models import CONFIGURED
from tests.fakes.sources import FakeContacts, FakeSourceDirectory
from tests.server.outbound.channels import FakeChannels

if TYPE_CHECKING:
    from collections.abc import AsyncIterator, Mapping

    from server.composition import Composer
    from server.contexts.steward.api import ConversationReply
    from server.kernel.events.envelope import EventEnvelope
    from server.kernel.gate.ports import GateRequest
    from server.kernel.models.ports import ModelRequest, UsagePurpose
    from server.kernel.scope import Scope

START = datetime(2026, 12, 3, 0, 52, tzinfo=UTC)
"""假时钟起点：北京时间 2026-12-03 08:52。"""
OWNER_ID = "own_a"
OWNER_NAME = "陈明"
ZHANG_EMAIL = "zhang.wei@example.com"
HEADERS = {"X-Test-Owner": OWNER_ID}
MODULE = __name__
_KEY = base64.b64encode(b"n" * 32).decode()


def compose(composer: Composer) -> None:
    """补齐还没人实现的端口（第二版的新端口一并），只是不交命令总线（同评测的第二版补齐）。"""
    from tests.fakes.composition import fake_ports

    taken = set(composer.ports()) | composer.promised_ports()
    for port_type, impl in fake_ports(v2=composer.v2_active()).items():
        if port_type not in taken and port_type is not CommandBus:
            composer.provide(port_type, impl)


def config(*, v2: bool = True, outbound: bool = True) -> ServerConfig:
    """第一版开着、核心存储在内存、测试认证开着；第二版总开关与对外段按参数，其余六段开着。"""
    segments: dict[str, Any] = {name: {"enabled": True} for name in V2_SEGMENTS}
    segments["outbound"] = {"enabled": outbound}
    return ServerConfig.model_validate({
        "data_dir": "/var/lib/xuanpu", "root_key_hash": "e" * 64,
        "master_keys": {"k1": _KEY}, "primary_master_key": "k1",
        "v1": {"enabled": True, "test_auth": True, "core": {"backend": "memory"}},
        "v2": {"enabled": v2, **segments}})


class OpenIdContacts(FakeContacts):
    """外部 id 长得像飞书 ``open_id`` 的假通讯录。"""

    def _new_id(self) -> str:
        """``ou_`` 开头的新 id。"""
        return f"ou_{next(self._ids):032x}"


class DayLater:
    """久不回的规划：一律 24 小时后到点，不先提醒；记下被问的请求。"""

    def __init__(self) -> None:
        """空记录。"""
        self.calls: list[GateRequest] = []

    async def plan(self, request: GateRequest, *, now: datetime) -> SilencePlan | None:
        """24 小时后到点。"""
        self.calls.append(request)
        return SilencePlan(wait_until=now + timedelta(hours=24), remind_at=None)


def step(text: str, *calls: tuple[str, Mapping[str, Any]]) -> Any:
    """脚本的一步（评测替身约定）：回复的文字加若干工具调用，交给 ``ButlerProtocolModel`` 回放。"""

    def answer(_request: ModelRequest) -> ModelResponse:
        """固定的回答。"""
        tool_calls = [{"call_id": f"c{i}", "name": name, "arguments": dict(args)}
                      for i, (name, args) in enumerate(calls)]
        tool_calls.append({"call_id": "meta", "name": REPLY_TOOL,
                           "arguments": {"claims": [], "asks_owner": False}})
        return ModelResponse(text=text, tool_calls=tool_calls, citations=[],
                             usage=Usage(10, 5, Decimal("0")))

    return answer


class RecordingModel(ButlerProtocolModel):
    """``ButlerProtocolModel`` 之外记下每次请求给模型的工具名（查管家工具里有没有 ``outbound_*``）。"""

    def __init__(self, **kwargs: Any) -> None:
        """参数同 ``ButlerProtocolModel``。"""
        super().__init__(**kwargs)
        self.offered: set[str] = set()

    async def complete(self, scope: Scope, request: ModelRequest, *, purpose: UsagePurpose,
                       commission_id: str | None = None) -> ModelResponse:
        """记下工具名，再照协议回答。"""
        self.offered |= {str(t["name"]) for t in request.tools}
        return await super().complete(scope, request, purpose=purpose,
                                      commission_id=commission_id)


@dataclass
class E2EWorld:
    """装好的整机（见模块文档）。"""

    composer: Composer
    channels: FakeChannels
    contacts: OpenIdContacts
    model: RecordingModel
    clock: Any
    owner: Scope
    http: httpx.AsyncClient | None = None
    _requests: int = 0

    @property
    def butler(self) -> Scope:
        """管家执行者。"""
        return self.owner.as_actor(Actor("butler", "butler"))

    @property
    def gate(self) -> Gate:
        """组合出来的闸门。"""
        return cast("Gate", self.composer.port(Gate))

    @property
    def storage(self) -> Storage:
        """组合出来的存储。"""
        return cast("Storage", self.composer.port(Storage))

    async def settle(self) -> None:
        """等后台的事件处理（门后执行、拟稿状态的订阅……）都办完。"""
        await anyio.wait_all_tasks_blocked()

    async def say(self, text: str, *calls: tuple[str, Mapping[str, Any]],
                  reply: str = "好的。") -> ConversationReply:
        """主人说一句；模型这一轮照 ``calls`` 调工具、回 ``reply``。等这一轮与它引出的处理都办完。"""
        self.model.script.append(step(reply, *calls))
        self._requests += 1
        api = cast("ConversationApi", self.composer.port(ConversationApi))
        out = await api.say(self.owner, text, request_id=f"e2e-{self._requests}")
        await self.settle()
        return out

    async def envelopes(self, type: str | None = None) -> list[EventEnvelope]:
        """这位主人的事件（给了类型只看那一类）。"""
        types = None if type is None else [type]
        reader = cast("EventReader", self.composer.port(EventReader))
        return await reader.read(self.owner, types=types, limit=1000)

    async def events(self, type: str) -> list[dict[str, Any]]:
        """某类事件的载荷。"""
        return [dict(e.payload) for e in await self.envelopes(type)]


@asynccontextmanager
async def e2e_world(platform: Any = None, *, v2: bool = True,
                    outbound: bool = True) -> AsyncIterator[E2EWorld]:
    """装好、启动整机；给了平台另挂一个 HTTP 客户端（测试认证）。"""
    overrides, clock = pinned_ports(START, model="scripted", gate="table",
                                    resolve_gate=lambda: holder["c"].port(Gate), v2=v2)
    holder: dict[str, Composer] = {}
    budget = cast("UsageBudget", overrides[UsageBudget])
    model = RecordingModel(budget=budget, provider_info=CONFIGURED, locale="zh")
    channels = FakeChannels(owner_id=OWNER_ID)
    contacts = OpenIdContacts(source_id="feishu.contact")
    sources = FakeSourceDirectory()
    sources.connect(OWNER_ID, "contact", contacts, primary=True)
    cast("Any", overrides[OwnerProfiles]).set(OWNER_ID, display_name=OWNER_NAME)
    overrides |= {ModelGateway: model, ChannelSenders: channels, SourceDirectory: sources,
                  SilencePlanner: DayLater()}
    composer = compose_all(config(v2=v2, outbound=outbound),
                           modules=[*lane_modules(), MODULE], overrides=overrides)
    holder["c"] = composer
    async with composer.run():
        owner = await composer.port(ScopeIssuer).owner(OwnerId(OWNER_ID))
        contacts.seed(owner, name="老张", emails=(ZHANG_EMAIL,))
        world = E2EWorld(composer, channels, contacts, model, clock, owner)
        if platform is None:
            yield world
            return
        app = create_app(platform, composer=composer)
        async with httpx.AsyncClient(transport=httpx.ASGITransport(app=app),
                                     base_url="http://xuanpu") as http:
            world.http = http
            yield world


__all__ = ["HEADERS", "MODULE", "OWNER_ID", "OWNER_NAME", "START", "ZHANG_EMAIL", "E2EWorld", "compose",
           "config", "e2e_world", "step"]
